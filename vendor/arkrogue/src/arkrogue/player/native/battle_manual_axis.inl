    static constexpr ManualAxisCapabilities kManualAxisCapabilities{
        .queue = true, .same_frame_queue = true, .paused_ui = true};

    std::optional<std::int32_t> ObservedManualAxisSeed() {
        if (!manual_axis) return std::nullopt;
        return ObservedInputSeed();
    }

    std::optional<std::int32_t> ObservedInputSeed() {
        auto* values = ExecuteLua("local battle = __ark_player_battle_lifecycle; "
            "return battle.observed_seed_session == battle.session and battle.observed_seed == " +
            std::to_string(configuration.seed));
        const auto handle = runtime->Root(values);
        bool matched;
        try {
            matched = ReadBox<bool>(*runtime, runtime->ArrayGetValue(values, 0));
        } catch (...) {
            runtime->Unroot(handle);
            throw;
        }
        runtime->Unroot(handle);
        if (!matched) return std::nullopt;
        return configuration.seed;
    }

    bool RejectManualAxis(const AxisAction& action, std::string_view reason) {
        manual_axis->Reject(reason);
        AxisReceipt("rejected", reason, &action);
        InterruptAxis(reason);
        error = reason;
        state = BattleStartupState::Failed;
        return false;
    }

    std::optional<std::int32_t> ManualQueueSize(Object* queue) const {
        auto* entries = queue ? runtime->GetField<Object*>(queue, "m_queue") : nullptr;
        if (!entries) return std::nullopt;
        return ReadBox<std::int32_t>(*runtime, Call(entries, "get_Count"));
    }

    Object* ManualAxisCard(Object* deck, const std::string& id) {
        auto* cards = deck ? Call(deck, "get_cards") : nullptr;
        if (cards == nullptr) return nullptr;
        Object* match = nullptr;
        const auto count = runtime->ArrayLength(cards);
        for (std::size_t i = 0; i < count; ++i) {
            auto* card = runtime->ArrayGetValue(cards, i);
            if (card && OptionalString(Call(card, "get_key")) == id) {
                if (match) return nullptr;
                match = card;
            }
        }
        return match;
    }

    bool ManualAxisUnitAt(std::uint32_t card_uid, std::int32_t row,
                         std::int32_t col, std::int32_t direction) {
        auto* manager = Call(controller, "get_unitManager");
        auto* units = manager ? Call(manager, "get_characters") : nullptr;
        if (units == nullptr) return false;
        const auto count = ReadBox<std::int32_t>(*runtime, Call(units, "get_count"));
        auto* character = Type("Torappu.Battle", "Character");
        for (std::int32_t i = 0; i < count; ++i) {
            auto* unit = Call(units, "get_Item", {&i});
            if (!runtime->IsInstance(unit, character) ||
                    !ReadBox<bool>(*runtime, Call(unit, "get_alive")) ||
                    ReadBox<std::uint32_t>(*runtime, Call(unit, "get_cardUid")) != card_uid) continue;
            const auto position = ReadBox<native::GridPosition>(*runtime, Call(unit, "get_gridPosition"));
            return position.row == row && position.col == col &&
                ReadBox<std::int32_t>(*runtime, Call(unit, "get_direction")) == direction;
        }
        return false;
    }

    std::int32_t AxisDirection(const AxisAction& action) const {
        auto name = action.direction;
        std::transform(name.begin(), name.end(), name.begin(), [](char c) { return static_cast<char>(c - 'a' + 'A'); });
        return runtime->GetStaticField<std::int32_t>(
            Type("Torappu", "SharedConsts+Direction", "Torappu.Common"), name);
    }

    struct ManualDeployment {
        Object* card;
        Object* tile;
        std::uint32_t card_uid;
        std::int32_t direction;
    };

    std::int32_t ManualPlayerSide() const {
        return runtime->GetStaticField<std::int32_t>(
            Type("Torappu", "PlayerSide", "Torappu.Common"), "DEFAULT");
    }

    std::optional<ManualDeployment> PrepareManualDeployment(const AxisAction& action) {
        auto side = ManualPlayerSide();
        auto* card = ManualAxisCard(Token(controller, native::MethodId::GetSideDeck, {&side}),
                                    configuration.operators.at(action.slot).id);
        if (!card) {
            RejectManualAxis(action, "axis_card_identity_unavailable");
            return std::nullopt;
        }
        if (!ReadBox<bool>(*runtime, Call(card, "get_readyToSpawn"))) {
            const bool ready = ReadBox<bool>(*runtime, Call(card, "get_readyToSpawnWithoutCheckCost"));
            RejectManualAxis(action, ready ? "insufficient_cost" : "card_not_ready");
            return std::nullopt;
        }

        auto row = action.y;
        auto col = action.x;
        auto* map = Call(controller, "get_map");
        if (!map || row >= ReadBox<std::int32_t>(*runtime, Call(map, "get_height")) ||
                col >= ReadBox<std::int32_t>(*runtime, Call(map, "get_width"))) {
            RejectManualAxis(action, "invalid_tile");
            return std::nullopt;
        }
        auto* tile = Token(map, native::MethodId::GetMapTile, {&row, &col});
        if (!tile) {
            RejectManualAxis(action, "invalid_tile");
            return std::nullopt;
        }
        return ManualDeployment{card, tile, ReadBox<std::uint32_t>(*runtime, Call(card, "get_uniqueId")),
            AxisDirection(action)};
    }

    bool RequestManualDeployment(const AxisAction& action, ManualDeployment& deployment) {
        bool check_host = true;
        bool manual = true;
        bool ignore_advanced = false;
        if (!ReadBox<bool>(*runtime, Token(deployment.card, native::MethodId::CardCheckBuildable,
                {deployment.tile, &check_host, &manual, &ignore_advanced}))) {
            return RejectManualAxis(action, "tile_not_buildable");
        }
        if (!ReadBox<bool>(*runtime, Token(controller, native::MethodId::PlayerOpSpawn,
                {&deployment.card_uid, &deployment.direction, deployment.tile}))) {
            return RejectManualAxis(action, "operation_rejected");
        }
        return true;
    }

    bool ApplyManualDeployment(const AxisAction& action, const AxisFrameObservation& observation,
                               Object* queue) {
        auto deployment = PrepareManualDeployment(action);
        if (!deployment) return false;
        auto side = ManualPlayerSide();
        const auto card_cost = ReadBox<std::int32_t>(*runtime, Call(deployment->card, "get_cost"));
        const auto cost_before = ReadBox<std::int32_t>(*runtime, Token(controller, native::MethodId::GetCost, {&side}));
        if (!manual_axis->Accept(observation)) return RejectManualAxis(action, manual_axis->Error());

        {
            ImmediateDeployment immediate(*runtime, queue);
            if (immediate.Blocked()) return RejectManualAxis(action, "pending_operation_exists");
            if (!RequestManualDeployment(action, *deployment)) return false;
        }

        const auto consumed = BattleInspection::FrameNumber(*runtime);
        const auto cost_after = ReadBox<std::int32_t>(*runtime, Token(controller, native::MethodId::GetCost, {&side}));
        if (ManualQueueSize(queue) != 0 ||
                !ManualAxisUnitAt(deployment->card_uid, action.y, action.x, deployment->direction) ||
                cost_before - cost_after != card_cost) {
            return RejectManualAxis(action, "action_effect_unconfirmed");
        }
        const auto effect = BattleInspection::FrameNumber(*runtime);
        if (!manual_axis->Confirm(session_number, action.action_id, consumed, effect)) {
            return RejectManualAxis(action, "action_frame_mismatch");
        }
        AxisReceipt("applied", "paused_deployment_confirmed", &action, observation.frame, consumed, effect);
        PlayerLog(log, "axis_paused_deployment id=" + action.action_id + " frame=" + std::to_string(effect) +
            " row=" + std::to_string(action.y) + " col=" + std::to_string(action.x) + " direction=" + action.direction +
            " cost_before=" + std::to_string(cost_before) + " cost_after=" + std::to_string(cost_after));
        return true;
    }

    bool PollManualPaused(std::uint32_t frame) {
        const auto* action = manual_axis->NextAction();
        if (!action) return true;
        if (frame < action->frame) return true;
        if (frame > action->frame) return RejectManualAxis(*action, "missed_frame");
        if (ReadBox<bool>(*runtime, Call(controller, "get_isAutoReplayOn"))) {
            return RejectManualAxis(*action, "auto_replay_active");
        }

        struct ScopedBattlePause final {
            Impl& owner;
            std::int32_t pause_key;
            bool restore = false;

            ScopedBattlePause(Impl& owner, std::int32_t pause_key)
                : owner(owner), pause_key(pause_key) {
                bool paused = ReadBox<bool>(*owner.runtime, owner.Call(owner.controller, "get_isPaused"));
                if (!paused) {
                    paused = true;
                    owner.Call(owner.controller, "SetPaused", {&paused, &this->pause_key});
                    restore = true;
                }
            }

            ~ScopedBattlePause() {
                if (!restore) return;
                try {
                    bool paused = false;
                    owner.Call(owner.controller, "SetPaused", {&paused, &pause_key});
                } catch (...) {}
            }

            ScopedBattlePause(const ScopedBattlePause&) = delete;
            ScopedBattlePause& operator=(const ScopedBattlePause&) = delete;
        };

        const auto pause_key = runtime->GetStaticField<std::int32_t>(
            Type("Torappu.Battle", "Consts+BattlePauseKey"), "UI_CONTROLLER");
        ScopedBattlePause scoped_pause(*this, pause_key);
        auto* queue = runtime->GetField<Object*>(controller, "m_playerOpQueue");
        while (action && action->frame == frame) {
            const AxisFrameObservation observation{session_number, BattleInspection::FrameNumber(*runtime),
                ReadBox<bool>(*runtime, Call(controller, "get_isPaused")), ManualQueueSize(queue) == 0};
            const auto cursor = manual_axis->Observe(observation);
            if (cursor != AxisCursorState::Ready) {
                const auto reason = manual_axis->Error();
                return RejectManualAxis(*action, reason.empty() ? "action_frame_unconfirmed" : reason);
            }
            if (!ApplyManualDeployment(*action, observation, queue)) return false;
            action = manual_axis->NextAction();
        }
        return true;
    }

    void ObserveAxisDeployment(std::uint32_t card_uid, std::int32_t direction, bool spawned,
                               std::uint32_t consumed) {
        for (auto& binding : axis_spawn_bindings) {
            if (binding.observed || binding.card_uid != card_uid || binding.direction != direction) continue;
            const auto& action = *binding.action;
            if (!spawned) {
                binding.refused = true;
                continue;
            }
            if (!ManualAxisUnitAt(card_uid, action.y, action.x, direction)) continue;
            const auto effect = BattleInspection::FrameNumber(*runtime);
            AxisReceipt("applied", "original_queued_deployment_observed", &action,
                binding.accepted_frame, consumed, effect);
            binding.observed = true;
            return;
        }
    }

    const AxisAction* NextManualQueueAction() {
        const auto& actions = configuration.axis->actions;
        while (manual_queue_index < actions.size()) {
            const auto& action = actions[manual_queue_index];
            if (action.phase == AxisPhase::Queue) return &action;
            ++manual_queue_index;
        }
        return nullptr;
    }

    bool PollManualQueue(std::uint32_t frame) {
        const auto* action = NextManualQueueAction();
        if (!action) return true;
        if (action->frame == 0 || frame >= action->frame) return RejectManualAxis(*action, "missed_queue_submission_frame");
        if (frame != action->frame - 1) return true;
        auto* queue = runtime->GetField<Object*>(controller, "m_playerOpQueue");
        if (ManualQueueSize(queue) != 0) return RejectManualAxis(*action, "pending_operation_exists");
        if (!runtime->GetField<bool>(queue, "m_shouldQueueOps") ||
                ReadBox<bool>(*runtime, Call(controller, "get_isPaused"))) {
            return RejectManualAxis(*action, "manual_queue_unavailable");
        }
        const auto target = action->frame;
        std::int32_t pending = 0;
        while (action && action->frame == target) {
            auto deployment = PrepareManualDeployment(*action);
            if (!deployment || !RequestManualDeployment(*action, *deployment)) return false;
            if (ManualQueueSize(queue) != ++pending) return RejectManualAxis(*action, "queue_acceptance_unconfirmed");
            axis_spawn_bindings.push_back({action, deployment->card_uid, deployment->direction, frame});
            AxisReceipt("queued", "original_queue_accepted", action, frame);
            ++manual_queue_index;
            action = NextManualQueueAction();
        }
        return true;
    }

    bool PollManualAxis(Object* current, bool before_tick) {
        if (!manual_axis || !controller || current != controller ||
                !ReadBox<bool>(*runtime, Call(controller, "get_isPlaying"))) return true;
        const auto frame = BattleInspection::FrameNumber(*runtime);
        if (!before_tick) {
            for (const auto& binding : axis_spawn_bindings) {
                if (!binding.observed && binding.action->frame <= frame) {
                    return RejectManualAxis(*binding.action,
                        binding.refused ? "operation_rejected" : "queued_deployment_unconfirmed");
                }
            }
            return true;
        }
        return PollManualPaused(frame) && PollManualQueue(frame);
    }
