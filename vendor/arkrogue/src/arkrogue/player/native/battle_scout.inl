// Included inside BattleEvents. Only the isolated headless scout has this stream.
// An intervention is never reported as a playable result, even on a trace error.
struct ExitSample { std::uint32_t uid, frame; int life, temporary; };
struct Scout {
    std::optional<std::uint32_t> boundary;
    bool passive{};
    bool applied{};
    std::set<std::uint32_t> tile_frames;
    std::set<std::uint32_t> spawned;
    std::vector<ExitSample> exits;
    std::string status, hand;
} scout_;

static std::string Flag(bool value) { return value ? "true" : "false"; }

static std::string ActionFields(Runtime& rt, Object* action) {
    auto* key = rt.GetField<Object*>(action, "key");
    return ",\"key\":" + (key ? QuoteJson(rt.ReadString(key)) : "null") +
        ",\"route\":" + std::to_string(rt.GetField<int>(action, "routeIndex")) +
        ",\"extra_route\":" + Flag(rt.GetField<bool>(action, "useExtraRoute"));
}

static std::string ActionSlot(std::size_t wave, std::size_t fragment, std::size_t action) {
    return ",\"action_id\":[" + std::to_string(wave) + "," + std::to_string(fragment) +
        "," + std::to_string(action) + "]";
}

// Some modes leave every ActionID zero and sourceScheduler null. Locate the
// exact action instance in the live wave arrays. Never key by enemy or route.
std::string ScoutSlot(Runtime& rt, Object* scheduler, Object* target) {
    auto* waves = Read(rt, scheduler, "get_waves");
    std::string result;
    for (std::size_t w = 0; waves && w < rt.ArrayLength(waves); ++w) {
        auto* wave = rt.ArrayGetValue(waves, w);
        auto* fragments = wave ? rt.GetField<Object*>(wave, "fragments") : nullptr;
        for (std::size_t f = 0; fragments && f < rt.ArrayLength(fragments); ++f) {
            auto* fragment = rt.ArrayGetValue(fragments, f);
            auto* actions = fragment ? rt.GetField<Object*>(fragment, "actions") : nullptr;
            for (std::size_t a = 0; actions && a < rt.ArrayLength(actions); ++a) {
                if (rt.ArrayGetValue(actions, a) != target) continue;
                if (!result.empty()) return {};
                result = ActionSlot(w, f, a);
            }
        }
    }
    return result;
}

void ScoutSchedule(Runtime& rt, Object* scheduler, std::uint32_t frame) {
    // After native random selection and rune activation. Omit disabled rows.
    auto* waves = Read(rt, scheduler, "get_waves");
    if (!waves) throw std::runtime_error("Scout has no main scheduler waves");
    Emit(Prefix("scout_schedule", frame) + ",\"waves\":" + std::to_string(rt.ArrayLength(waves)) +
         ",\"total\":" + std::to_string(Get<int>(rt, scheduler, "get_totalEnemiesCnt")));
    for (std::size_t w = 0; w < rt.ArrayLength(waves); ++w) {
        auto* wave = rt.ArrayGetValue(waves, w);
        if (!wave) throw std::runtime_error("Empty wave");
        Emit(Prefix("scout_wave", frame) + ",\"wave\":" + std::to_string(w) +
             ",\"pre_s\":" + Position(rt.GetField<float>(wave, "preDelay")) +
             ",\"post_s\":" + Position(rt.GetField<float>(wave, "postDelay")) +
             ",\"max_wait_s\":" + Position(rt.GetField<float>(wave, "maxTimeWaitingForNextWave")));
        auto* fragments = rt.GetField<Object*>(wave, "fragments");
        for (std::size_t f = 0; fragments && f < rt.ArrayLength(fragments); ++f) {
            auto* fragment = rt.ArrayGetValue(fragments, f);
            auto* actions = fragment ? rt.GetField<Object*>(fragment, "actions") : nullptr;
            for (std::size_t a = 0; actions && a < rt.ArrayLength(actions); ++a) {
                auto* action = rt.ArrayGetValue(actions, a);
                if (!action || rt.GetField<int>(action, "actionType") != 0 ||
                    !rt.GetField<bool>(action, "isValid")) continue;
                std::array<void*, 1> args{action};
                if (!Value<bool>(rt, Read(rt, scheduler, "CheckActionEnabled", args))) continue;
                const auto count = rt.GetField<int>(action, "count");
                if (count <= 0) continue;
                auto has_text = [&](const char* field) {
                    auto* value = rt.GetField<Object*>(action, field);
                    return value && !rt.ReadString(value).empty();
                };
                Emit(Prefix("scout_action", frame) + ActionSlot(w, f, a) + ActionFields(rt, action) +
                     ",\"wave\":" + std::to_string(w) + ",\"fragment\":" + std::to_string(f) +
                     ",\"count\":" + std::to_string(count) +
                     ",\"fragment_pre_s\":" + Position(rt.GetField<float>(fragment, "preDelay")) +
                     ",\"pre_s\":" + Position(rt.GetField<float>(action, "preDelay")) +
                     ",\"interval_s\":" + Position(rt.GetField<float>(action, "interval")) +
                     ",\"random\":" + Flag(has_text("randomSpawnGroupKey") || has_text("randomSpawnGroupPackKey")) +
                     ",\"block_fragment\":" + Flag(rt.GetField<bool>(action, "blockFragment")) +
                     ",\"dont_block_wave\":" + Flag(rt.GetField<bool>(action, "dontBlockWave")) +
                     ",\"not_counted\":" + Flag(rt.GetField<bool>(action, "notCountInTotal")));
            }
        }
    }
}

int SideValue(Runtime& rt, Object* controller, native::MethodId method) {
    std::array<void*, 1> args{&side_};
    return Value<int>(rt, rt.Call(controller, rt.FindBoundMethod(method), args));
}

// Sample the same tile predicate as a manual request. A sample applies only
// at its frame. It cannot guarantee subsequent command or deployment success.
void ScoutTiles(Runtime& rt, Object* controller, Object* cards, std::uint32_t frame) {
    auto* map = Read(rt, controller, "get_map");
    const int height = Get<int>(rt, map, "get_height");
    const int width = Get<int>(rt, map, "get_width");
    const auto* tile_at = rt.FindBoundMethod(native::MethodId::GetMapTile);
    const auto* check = rt.FindBoundMethod(native::MethodId::CardCheckBuildable);
    std::string options;
    for (std::size_t i = 0; cards && i < rt.ArrayLength(cards); ++i) {
        auto* card = rt.ArrayGetValue(cards, i);
        if (!card || Get<bool>(rt, card, "get_isHidden") ||
            !Get<bool>(rt, card, "get_readyToSpawn")) continue;
        const auto id = Get<std::uint32_t>(rt, card, "get_uniqueId");
        std::string cells;
        for (int r = 0; r < height; ++r) {
            for (int c = 0; c < width; ++c) {
                std::array<void*, 2> pos{&r, &c};
                auto* tile = rt.Call(map, tile_at, pos);
                if (!tile) continue;
                bool host = true, manual = true, ignore_advanced = false;
                std::array<void*, 4> args{tile, &host, &manual, &ignore_advanced};
                if (!Value<bool>(rt, rt.Call(card, check, args))) continue;
                if (!cells.empty()) cells += ",";
                cells += std::to_string(r * width + c);
            }
        }
        if (!options.empty()) options += ",";
        options += "{\"card\":" + std::to_string(id) + ",\"cells\":[" + cells + "]}";
    }
    Emit(Prefix("scout_tiles", frame) + ",\"width\":" + std::to_string(width) +
         ",\"options\":[" + options + "]");
}

void ScoutFrame(Runtime& rt, Object* controller, std::uint32_t frame) {
    auto* scheduler = Read(rt, controller, "get_scheduler");
    if (!scheduler) throw std::runtime_error("No scout scheduler");
    if (!last_) ScoutSchedule(rt, scheduler, frame);
    using M = native::MethodId;
    auto status = ",\"temporary\":" + std::to_string(SideValue(rt, controller, M::GetTempLifePoint)) +
        ",\"slots\":" + std::to_string(SideValue(rt, controller, M::GetRemainingCharacterCnt)) +
        ",\"remaining\":" + std::to_string(Get<int>(rt, controller, "get_remainingEnemiesCnt")) +
        ",\"spawned\":" + std::to_string(Get<std::uint32_t>(rt, scheduler, "get_spawnedEnemiesCnt")) +
        ",\"finished\":" + std::to_string(Get<int>(rt, scheduler, "get_finishedEnemiesCnt")) +
        ",\"missed\":" + std::to_string(Get<int>(rt, scheduler, "get_validMissedEnemiesCnt"));
    if (status != scout_.status) {
        Emit(Prefix("scout_status", frame) + status);
        scout_.status = std::move(status);
    }
    std::array<void*, 1> args{&side_};
    auto* deck = rt.Call(controller, rt.FindBoundMethod(M::GetSideDeck), args);
    auto* cards = deck ? Read(rt, deck, "get_cards") : nullptr;
    std::string hand;
    for (std::size_t i = 0; cards && i < rt.ArrayLength(cards); ++i) {
        auto* card = rt.ArrayGetValue(cards, i);
        if (!card) continue;
        auto* key = Read(rt, card, "get_key");
        if (!key) continue;
        if (!hand.empty()) hand += ",";
        hand += "{\"id\":" + QuoteJson(rt.ReadString(key)) +
            ",\"card\":" + std::to_string(Get<std::uint32_t>(rt, card, "get_uniqueId")) +
            ",\"cost\":" + std::to_string(Get<int>(rt, card, "get_cost")) +
            ",\"remaining\":" + std::to_string(Get<int>(rt, card, "get_remainingCnt")) +
            ",\"hidden\":" + Flag(Get<bool>(rt, card, "get_isHidden")) +
            ",\"ready\":" + Flag(Get<bool>(rt, card, "get_readyToSpawn")) +
            ",\"ready_except_cost\":" + Flag(Get<bool>(rt, card, "get_readyToSpawnWithoutCheckCost")) + "}";
    }
    const bool refresh = !last_ || hand != scout_.hand;
    if (refresh) {
        Emit(Prefix("scout_hand", frame) + ",\"hand\":[" + hand + "]");
        scout_.hand = std::move(hand);
    }
    if (refresh || frame % 30 == 0 || frame == scout_.boundary || scout_.tile_frames.contains(frame))
        ScoutTiles(rt, controller, cards, frame);
}

void ScoutUnit(Runtime& rt, Object* entity, Key key, std::uint32_t frame, Unit& unit) {
    auto state = ",\"attacking\":" + Flag(Get<bool>(rt, entity, "get_isInAttackState"));
    if (key.first) {
        state += ",\"capacity\":" + std::to_string(Get<int>(rt, entity, "get_blockCnt")) +
            ",\"occupied\":" + std::to_string(Get<int>(rt, entity, "get_blockedTotalVolumn"));
    } else {
        auto* blocker = Read(rt, entity, "get_blocker");
        state += ",\"blocker\":" + (blocker ? std::to_string(InstanceId(rt, blocker)) : "null") +
            ",\"volume\":" + std::to_string(Get<int>(rt, entity, "get_blockVolume")) +
            ",\"life_cost\":" + std::to_string(Get<int>(rt, entity, "get_lifePointReduce"));
    }
    if (unit.scout_state != state) {
        Emit(UnitPrefix("scout_unit", frame, key) + state);
        unit.scout_state = std::move(state);
    }
}

public:
bool Scouting() const noexcept { return scout_.passive || scout_.boundary.has_value(); }

void ConfigureScout(bool experiment) {
    scout_ = {};
    char text[16]{};
    const auto length = GetEnvironmentVariableA("ARKROGUE_SCOUT_AT", text, sizeof(text));
    if (!length) return;
    if (!experiment || length >= sizeof(text) ||
        !GetEnvironmentVariableW(L"ARKROGUE_QUIET", nullptr, 0) ||
        GetEnvironmentVariableW(L"ARKROGUE_REWIND_LAB", nullptr, 0))
        throw std::runtime_error("Scout requires an isolated quiet experiment");
    auto frame = [](std::string_view value) {
        std::uint32_t t{};
        const auto end = value.data() + value.size();
        const auto parsed = std::from_chars(value.data(), end, t);
        if (parsed.ec != std::errc{} || parsed.ptr != end || t > 2147483647u)
            throw std::runtime_error("Invalid scout frame");
        return t;
    };
    scout_.passive = std::string_view(text, length) == "passive";
    if (!scout_.passive) scout_.boundary = frame({text, length});
    std::array<char, 8192> extra{};
    const auto size = GetEnvironmentVariableA("ARKROGUE_SCOUT_TILES", extra.data(),
        static_cast<DWORD>(extra.size()));
    if (size >= extra.size()) throw std::runtime_error("Too many tile samples");
    std::string_view pending(extra.data(), size);
    while (!pending.empty()) {
        const auto pos = pending.find(',');
        scout_.tile_frames.insert(frame(pending.substr(0, pos)));
        if (pos == std::string_view::npos) break;
        pending.remove_prefix(pos + 1);
    }
}

std::string ScoutReceipt(std::string_view engine_result) const {
    if (!Scouting()) return {};
    const auto at = scout_.boundary ? std::to_string(*scout_.boundary) : std::string("null");
    return ",\n\"scout\":{\"at\":" + at +
        ",\"applied\":" + Flag(scout_.applied) + ",\"engine_stop\":" +
        QuoteJson(engine_result == "win" ? "finished" : engine_result == "lose" ? "lost" : "interrupted") +
        ",\"certification_eligible\":false}";
}

// Run after the previous boundary has been observed and immediately before the
// original update. One grant only. No changes to the level, enemies or scheduler.
void BeforeScoutFrame(Runtime& rt, Object* controller) noexcept {
    if (!scout_.boundary || scout_.applied || last_ != scout_.boundary) return;
    try {
        if (BattleInspection::FrameNumber(rt) != *scout_.boundary)
            throw std::runtime_error("Unexpected scout boundary");
        using M = native::MethodId;
        const auto life = SideValue(rt, controller, M::GetLifePoint);
        const auto before = SideValue(rt, controller, M::GetTempLifePoint);
        if (life < 1 || before < 0 || before > 1000000)
            throw std::runtime_error("Invalid pre-defeat life");
        int reserve = before + 4096;
        std::array<void*, 2> args{&reserve, &side_};
        rt.Call(controller, rt.FindBoundMethod(M::ScoutSetTempLifePoint), args);
        const auto after = SideValue(rt, controller, M::GetTempLifePoint);
        if (after != reserve || life != SideValue(rt, controller, M::GetLifePoint))
            throw std::runtime_error("Temporary life was not applied in isolation");
        scout_.applied = true;
        Emit(Prefix("lab_scout", *last_) + ",\"life\":" + std::to_string(life) +
             ",\"before\":" + std::to_string(before) + ",\"after\":" + std::to_string(after));
    } catch (const std::exception& error) { Fail(error.what()); }
}

void ScoutSpawn(Runtime& rt, Object* controller, Object* enemy) noexcept {
    try {
        const auto uid = InstanceId(rt, enemy);
        if (uid && !scout_.spawned.insert(uid).second) return; // Nested CreateEnemy overloads.
        auto* options = Read(rt, enemy, "get_options");
        auto* source = rt.GetField<Object*>(options, "sourceScheduler");
        auto* action = rt.GetField<Object*>(options, "actionData");
        const bool summon = rt.GetField<bool>(options, "isSummon");
        auto* scheduler = Read(rt, controller, "get_scheduler");
        const auto slot = (action && !summon && (!source || source == scheduler))
            ? ScoutSlot(rt, scheduler, action) : std::string{};
        auto* id = Read(rt, enemy, "get_id");
        Emit(UnitPrefix("scout_spawn", BattleInspection::FrameNumber(rt), {false, uid}) +
             ",\"id\":" + (id ? QuoteJson(rt.ReadString(id)) : "null") +
             ",\"summon\":" + Flag(summon) + ",\"main\":" + Flag(!slot.empty()) + slot +
             (action ? ActionFields(rt, action) : std::string{}));
    } catch (const std::exception& error) { Fail(error.what()); }
}

void ScoutExit(Runtime& rt, Object* controller, Object* enemy, bool before) noexcept {
    try {
        using M = native::MethodId;
        const auto life = SideValue(rt, controller, M::GetLifePoint);
        const auto temporary = SideValue(rt, controller, M::GetTempLifePoint);
        if (before) {
            scout_.exits.push_back({InstanceId(rt, enemy), BattleInspection::FrameNumber(rt), life, temporary});
            return;
        }
        if (scout_.exits.empty()) throw std::runtime_error("Missing scout exit start");
        const auto event = scout_.exits.back();
        scout_.exits.pop_back();
        Emit(UnitPrefix("scout_exit", event.frame, {false, event.uid}) +
             ",\"life_before\":" + std::to_string(event.life) + ",\"life\":" + std::to_string(life) +
             ",\"temp_before\":" + std::to_string(event.temporary) + ",\"temporary\":" + std::to_string(temporary) +
             ",\"nested\":" + Flag(!scout_.exits.empty()));
    } catch (const std::exception& error) { Fail(error.what()); }
}
