// Included by BattleStartup::Impl. Original objects remain on the Unity thread.
std::string record_decision = "unavailable";
std::string operation_record_path;
std::string record_error;
std::string pending_operation_record;
struct DuelConfirmation {
    std::uint32_t frame;
    std::int32_t first_withdrawal;
    std::int32_t withdrawal_count;
};
std::optional<DuelConfirmation> recorded_duel_confirmation;
std::optional<std::uint32_t> replay_duel_confirmation_frame;
std::string duel_record_error;
bool capturing_duel_confirmation = false;
Object* replay_journal = nullptr;
Object* record_prompt = nullptr;
Object* record_prompt_text = nullptr;
Object* record_choice_query = nullptr;
std::optional<std::int32_t> replay_seed;
bool operation_record_prepared = false;

struct AxisAutoJournalInput {
    std::vector<std::string> timestamps;
    std::string metadata;
};
std::optional<AxisAutoJournalInput> axis_auto_journal;
AxisNativeAutoGuard axis_auto_guard;
Object* axis_auto_controller = nullptr;

std::filesystem::path OperationPath() const {
    const auto& run = *configuration.operation_record;
    const auto key = run.theme + "\n" + run.account_id + "\n" + std::to_string(run.start) + "\n" + configuration.stage_id;
    return records_directory / "operations" / (TextSha256(key) + ".json");
}

Object* RecordJson(std::string_view text) {
    return Keep(Static(Type("Newtonsoft.Json.Linq", "JObject", "Newtonsoft.Json"), "Parse", {String(text)}));
}

void RecordKind(Object* token, std::string_view kind) {
    if (!token || ReadBox<std::int32_t>(*runtime, Call(token, "get_Type")) !=
            Enum("Newtonsoft.Json.Linq", "JTokenType", kind, "Newtonsoft.Json")) {
        throw std::runtime_error("作战记录字段类型无效：" + std::string(kind));
    }
}

Object* OptionalRecordField(Object* object, std::string_view name) {
    RecordKind(object, "Object");
    return Keep(Call(object, "GetValue", {String(name)}));
}

Object* RecordField(Object* object, std::string_view name) {
    auto* token = OptionalRecordField(object, name);
    if (!token) throw std::runtime_error("作战记录缺少字段：" + std::string(name));
    return token;
}

std::string RecordText(Object* object, std::string_view name) {
    auto* token = RecordField(object, name);
    RecordKind(token, "String");
    return runtime->ReadString(Keep(Call(token, "get_Value")));
}

std::int64_t RecordInteger(Object* object, std::string_view name,
        std::int64_t minimum, std::int64_t maximum) {
    auto* token = RecordField(object, name);
    RecordKind(token, "Integer");
    const auto text = runtime->ReadString(Keep(Call(token, "ToString")));
    std::int64_t value = 0;
    const auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
    if (parsed.ec != std::errc{} || parsed.ptr != text.data() + text.size() || value < minimum || value > maximum) {
        throw std::runtime_error("作战记录整数无效：" + std::string(name));
    }
    return value;
}

double RecordNumericToken(Object* token, std::string_view name) {
    const auto kind = ReadBox<std::int32_t>(*runtime, Call(token, "get_Type"));
    if (kind != Enum("Newtonsoft.Json.Linq", "JTokenType", "Integer", "Newtonsoft.Json") &&
            kind != Enum("Newtonsoft.Json.Linq", "JTokenType", "Float", "Newtonsoft.Json")) {
        throw std::runtime_error("作战记录时间类型无效：" + std::string(name));
    }
    const auto value = ReadBox<double>(*runtime, Keep(Token(nullptr, native::MethodId::JsonNumber, {token})));
    if (!std::isfinite(value) || value < 0 || value > std::numeric_limits<float>::max()) {
        throw std::runtime_error("作战记录时间无效：" + std::string(name));
    }
    return value;
}

double RecordNumber(Object* object, std::string_view name) {
    return RecordNumericToken(RecordField(object, name), name);
}

std::string RecordValueJson(Object* value) {
    return runtime->ReadString(Keep(Token(nullptr, native::MethodId::SerializeJson, {value})));
}

std::string ProjectRecordJournal(Object* source, const std::optional<DuelConfirmation>& confirmation = {}) {
    auto* logs = RecordField(source, "logs");
    RecordKind(logs, "Array");
    const auto count = ReadBox<std::int32_t>(*runtime, Call(logs, "get_Count"));
    if (count < 0 || count > 16384) throw std::runtime_error("作战记录操作数量超过限制");
    if (confirmation && (confirmation->first_withdrawal < 0 || confirmation->first_withdrawal > count ||
            confirmation->withdrawal_count < 0 || confirmation->withdrawal_count > count - confirmation->first_withdrawal)) {
        throw std::runtime_error("选敌确认对应的撤退范围无效");
    }
    double previous = 0;
    std::string projected = "[";
    for (std::int32_t i = 0; i < count; ++i) {
        auto* item = Keep(Token(logs, native::MethodId::JsonArrayGet, {&i}));
        const auto timestamp = RecordNumber(item, "timestamp");
        if (timestamp < previous) throw std::runtime_error("作战记录操作时间顺序无效");
        previous = timestamp;
        auto* signature = RecordField(item, "signiture");
        RecordInteger(signature, "uniqueId", 0, std::numeric_limits<std::uint32_t>::max());
        const auto character = RecordText(signature, "charId");
        if (character.empty() || character.size() > 4096) throw std::runtime_error("作战记录单位身份无效");
        const auto op = RecordInteger(item, "op", 0, std::numeric_limits<std::int32_t>::max());
        if (op != Enum("Torappu.Battle", "PlayerOperationType", "SPAWN") &&
                op != Enum("Torappu.Battle", "PlayerOperationType", "WITHDRAW") &&
                op != Enum("Torappu.Battle", "PlayerOperationType", "SKILL")) {
            throw std::runtime_error("作战记录包含原版重放不支持的操作");
        }
        RecordInteger(item, "direction", std::numeric_limits<std::int32_t>::min(), std::numeric_limits<std::int32_t>::max());
        auto* position = RecordField(item, "pos");
        RecordInteger(position, "row", std::numeric_limits<std::int32_t>::min(), std::numeric_limits<std::int32_t>::max());
        RecordInteger(position, "col", std::numeric_limits<std::int32_t>::min(), std::numeric_limits<std::int32_t>::max());
        auto* extra = RecordField(item, "extraInfo");
        const auto extra_kind = ReadBox<std::int32_t>(*runtime, Call(extra, "get_Type"));
        if (extra_kind != Enum("Newtonsoft.Json.Linq", "JTokenType", "String", "Newtonsoft.Json") &&
                extra_kind != Enum("Newtonsoft.Json.Linq", "JTokenType", "Null", "Newtonsoft.Json")) {
            throw std::runtime_error("作战记录操作附加参数无效");
        }
        if (confirmation && i >= confirmation->first_withdrawal &&
                i - confirmation->first_withdrawal < confirmation->withdrawal_count) {
            if (op != Enum("Torappu.Battle", "PlayerOperationType", "WITHDRAW")) {
                throw std::runtime_error("选敌确认产生了无法识别的作战记录条目");
            }
            continue;
        }
        if (projected.size() > 1) projected += ',';
        projected += "{\"timestamp\":" + RecordValueJson(RecordField(item, "timestamp")) +
            ",\"signiture\":{\"uniqueId\":" + RecordValueJson(RecordField(signature, "uniqueId")) +
            ",\"charId\":" + QuoteJson(character) + "},\"op\":" + std::to_string(op) +
            ",\"direction\":" + RecordValueJson(RecordField(item, "direction")) +
            ",\"pos\":{\"row\":" + RecordValueJson(RecordField(position, "row")) +
            ",\"col\":" + RecordValueJson(RecordField(position, "col")) +
            "},\"extraInfo\":" + RecordValueJson(extra) + "}";
    }
    projected += ']';
    RecordInteger(source, "randomSeed", std::numeric_limits<std::int32_t>::min(), std::numeric_limits<std::int32_t>::max());
    auto* metadata = RecordField(source, "metadata");
    RecordKind(metadata, "Object");
    RecordNumber(metadata, "standardPlayTime");
    RecordInteger(metadata, "gameResult", 0, std::numeric_limits<std::int32_t>::max());
    RecordInteger(metadata, "remainingLifePoint", 0, std::numeric_limits<std::int32_t>::max());
    return "{\"logs\":" + projected + ",\"randomSeed\":" + RecordValueJson(RecordField(source, "randomSeed")) +
        ",\"metadata\":" + RecordValueJson(metadata) + "}";
}

bool UsesDuelMode() const {
    return configuration.node_type == 262144;
}

std::uint32_t DuelConfirmationFrame() const {
    return ReadBox<std::uint32_t>(*runtime, Static(Type("Torappu.Battle", "BattleController"),
                                                 "get_fixedFrameCnt"));
}

std::int32_t DuelJournalSize() const {
    auto* logger = Call(controller, "get_logger");
    auto* logs = runtime->GetField<Object*>(logger, "m_logs");
    return ReadBox<std::int32_t>(*runtime, Call(logs, "get_Count"));
}

void ConfirmAndRecordDuelSelection(Object* mode, const il2cpp::Method* method,
                                   BattleStartup::DuelConfirmCallback original) {
    if (!controller || record_decision != "playing" || recorded_duel_confirmation ||
            capturing_duel_confirmation || !duel_record_error.empty() ||
            (state != BattleStartupState::Ready && state != BattleStartupState::Running)) {
        original(mode, method);
        return;
    }
    std::optional<DuelConfirmation> confirmation;
    try {
        if (mode == Call(controller, "get_gameMode") &&
                !runtime->GetField<bool>(mode, "m_receiveUIBtnStartConfirm")) {
            confirmation = DuelConfirmation{DuelConfirmationFrame(), DuelJournalSize(), 0};
        }
    } catch (const std::exception& exception) {
        duel_record_error = "无法记录选敌确认：" + std::string(exception.what());
    }
    capturing_duel_confirmation = confirmation.has_value();
    original(mode, method);
    capturing_duel_confirmation = false;
    if (!confirmation) return;
    try {
        if (!runtime->GetField<bool>(mode, "m_receiveUIBtnStartConfirm")) return;
        // 原版确认会自动撤退。重放同一个原版入口时，这些撤退也会重新发生。
        confirmation->withdrawal_count = DuelJournalSize() - confirmation->first_withdrawal;
        recorded_duel_confirmation = confirmation;
    } catch (const std::exception& exception) {
        duel_record_error = "无法记录选敌确认后的撤退：" + std::string(exception.what());
    }
}

std::string_view ReplayDuelSelection(Object* current) {
    if (!replay_duel_confirmation_frame || current != controller ||
            (state != BattleStartupState::Ready && state != BattleStartupState::Running)) return {};
    try {
        // 界面在战斗帧之间确认。下一次 FixedUpdate 之前提交，保留与原版日志的执行顺序。
        if (DuelConfirmationFrame() < *replay_duel_confirmation_frame) return {};
        replay_duel_confirmation_frame.reset();
        if (!ReadBox<bool>(*runtime, Call(controller, "get_isAutoReplayOn")) || recorded_duel_confirmation) return {};
        auto* mode = Call(controller, "get_gameMode");
        if (!ReadBox<bool>(*runtime, Call(mode, "CheckInRefreshStatus")) &&
                ReadBox<bool>(*runtime, Call(mode, "ExtraStartCheck"))) {
            Token(mode, native::MethodId::ConfirmDuelSelection);
            if (runtime->GetField<bool>(mode, "m_receiveUIBtnStartConfirm")) return {};
        }
        record_error = "代理作战在记录的战斗帧无法确认选敌";
    } catch (const std::exception& exception) {
        replay_duel_confirmation_frame.reset();
        record_error = "代理作战无法重放选敌确认：" + std::string(exception.what());
    }
    try {
        Token(controller, native::MethodId::CancelAutoReplay);
        record_error += "，已转为人工操作";
    } catch (const std::exception& exception) {
        error = record_error + "。无法退出代理：" + exception.what();
        state = BattleStartupState::Failed;
        step = "cancel_duel_replay_failed";
    }
    return record_error;
}

void CheckAxisAutoObjectSize(Object* object, std::int32_t count) {
    RecordKind(object, "Object");
    if (ReadBox<std::int32_t>(*runtime, Call(object, "get_Count")) != count) {
        throw std::runtime_error("native_auto_unexpected_fields");
    }
}

void PrepareAxisAutoJournal(const AxisSessionContext& axis) {
    if (configuration.operation_record || UsesDuelMode() || configuration.topic_id != "rogue_6") {
        throw std::runtime_error("native_auto_mode_not_representable");
    }
    if (axis.input_sha256 != configuration.snapshot_sha256) {
        throw std::runtime_error("native_auto_input_mismatch");
    }
    for (const auto& action : axis.actions) {
        if (action.phase != AxisPhase::Queue) {
            throw std::runtime_error("native_auto_paused_ui_not_representable");
        }
    }
    auto* payload = RecordJson(axis.auto_native_payload);
    CheckAxisAutoObjectSize(payload, 5);
    const auto seed = static_cast<std::int32_t>(RecordInteger(payload, "random_seed",
        std::numeric_limits<std::int32_t>::min(), std::numeric_limits<std::int32_t>::max()));
    const auto issue = CheckAxisNativeAutoIdentity(RecordText(payload, "schema"),
        RecordText(payload, "source_manifest_sha256"), configuration.source_manifest_sha256,
        seed, configuration.seed);
    if (!issue.empty()) throw std::runtime_error(std::string(issue));
    auto* metadata = RecordField(payload, "journal_metadata");
    CheckAxisAutoObjectSize(metadata, 3);
    const auto standard_play_time = RecordNumber(metadata, "standardPlayTime");
    const auto game_result = RecordInteger(metadata, "gameResult", 0, std::numeric_limits<std::int32_t>::max());
    const auto remaining_life = RecordInteger(metadata, "remainingLifePoint", 0,
        std::numeric_limits<std::int32_t>::max());
    auto* timestamps = RecordField(payload, "timestamps");
    RecordKind(timestamps, "Array");
    const auto count = ReadBox<std::int32_t>(*runtime, Call(timestamps, "get_Count"));
    if (count <= 0 || static_cast<std::size_t>(count) != axis.actions.size()) {
        throw std::runtime_error("native_auto_timestamp_count");
    }
    AxisAutoJournalInput prepared;
    std::vector<double> times;
    for (std::int32_t i = 0; i < count; ++i) {
        auto* token = Keep(Token(timestamps, native::MethodId::JsonArrayGet, {&i}));
        times.push_back(RecordNumericToken(token, "timestamps"));
        prepared.timestamps.push_back(RecordValueJson(token));
    }
    const auto timing_issue = CheckAxisNativeAutoTiming(times, axis.actions.size(), standard_play_time);
    if (!timing_issue.empty()) throw std::runtime_error(std::string(timing_issue));
    // Reference-format metadata is not a prediction or result of this attempt.
    prepared.metadata = "{\"standardPlayTime\":" + RecordValueJson(RecordField(metadata, "standardPlayTime")) +
        ",\"gameResult\":" + std::to_string(game_result) +
        ",\"remainingLifePoint\":" + std::to_string(remaining_life) + "}";
    axis_auto_journal = std::move(prepared);
}

Object* DeserializeOriginalJournal(std::string_view json) {
    auto* journal_type = New(Type("Torappu.Battle", "BattleLogger+Journal"), false);
    auto* reflected = Keep(Call(journal_type, "GetType"));
    auto* journal = Keep(Token(nullptr, native::MethodId::DeserializeJson, {String(json), reflected}));
    if (!journal) throw std::runtime_error("原版无法装载作战记录");
    return journal;
}

std::string MakeAxisAutoSignature(Object* player, const AxisAction& action) {
    auto* roster = runtime->GetField<Object*>(player, "characters");
    if (!roster) throw std::runtime_error("native_auto_roster_missing");
    const auto uid = OperatorUniqueId(action.slot, player);
    Object* original_character = nullptr;
    for (std::size_t i = 0; i < configuration.operators.size(); ++i) {
        auto* candidate = Keep(runtime->ArrayGetValue(roster, i));
        if (candidate && runtime->GetField<std::uint32_t>(candidate, "uniqueId") == uid) {
            if (original_character) throw std::runtime_error("native_auto_roster_identity_ambiguous");
            original_character = candidate;
        }
    }
    if (!original_character) throw std::runtime_error("native_auto_roster_identity_missing");
    auto* signature = Keep(Call(original_character, "TakeSigniture"));
    if (!signature) throw std::runtime_error("native_auto_signature_missing");
    auto* fields = RecordJson(RecordValueJson(signature));
    const auto given_uid = RecordInteger(fields, "uniqueId", 0, std::numeric_limits<std::uint32_t>::max());
    const auto given_id = RecordText(fields, "charId");
    const auto& member = configuration.operators.at(action.slot);
    if (given_uid != static_cast<std::int64_t>(uid) ||
            (given_id != member.id && given_id != member.base_id)) {
        throw std::runtime_error("native_auto_signature_mismatch");
    }
    return "{\"uniqueId\":" + std::to_string(uid) + ",\"charId\":" + QuoteJson(given_id) + "}";
}

void CompileAxisAutoJournal(Object* player, Object* level) {
    const auto& axis = *configuration.axis;
    const auto& timing = *axis_auto_journal;
    auto* map_data = runtime->GetField<Object*>(level, "mapData");
    if (!map_data) throw std::runtime_error("native_auto_level_map_missing");
    const auto width = ReadBox<std::int32_t>(*runtime, Call(map_data, "get_width"));
    const auto height = ReadBox<std::int32_t>(*runtime, Call(map_data, "get_height"));
    if (width <= 0 || height <= 0) throw std::runtime_error("native_auto_level_map_invalid");
    const auto op = Enum("Torappu.Battle", "PlayerOperationType", "SPAWN");
    std::string journal = "{\"logs\":[";
    for (std::size_t i = 0; i < axis.actions.size(); ++i) {
        const auto& action = axis.actions[i];
        if (action.x < 0 || action.x >= width || action.y < 0 || action.y >= height) {
            throw std::runtime_error("native_auto_tile_out_of_bounds");
        }
        const auto direction = AxisDirection(action);
        axis_spawn_bindings.push_back({&action, OperatorUniqueId(action.slot, player), direction, std::nullopt});
        if (i > 0) journal += ',';
        journal += "{\"timestamp\":" + timing.timestamps.at(i) +
            ",\"signiture\":" + MakeAxisAutoSignature(player, action) +
            ",\"op\":" + std::to_string(op) + ",\"direction\":" + std::to_string(direction) +
            ",\"pos\":{\"row\":" + std::to_string(action.y) + ",\"col\":" + std::to_string(action.x) +
            "},\"extraInfo\":null}";
    }
    // Both seed inputs agree. Do not overwrite the frozen battle seed with a
    // journal-origin override, as the older account-bound replay path can do.
    journal += "],\"randomSeed\":" + std::to_string(configuration.seed) +
        ",\"metadata\":" + timing.metadata + "}";
    replay_journal = DeserializeOriginalJournal(ProjectRecordJournal(RecordJson(journal)));
}

bool PollAxisAuto(Object* current, bool before_tick) {
    if (!axis_auto_journal || !current) return true;
    if (state == BattleStartupState::Cleaning || state == BattleStartupState::EnvironmentReady) return true;
    const auto previously_active = axis_auto_guard.saw_active;
    std::string_view reason;
    try {
        // FixedUpdate can be invoked before PollBattle sees the controller, or
        // for other objects. Limit monitoring to this Player's live singleton.
        auto* live = runtime->GetStaticField<Object*>(Type("Torappu.Battle", "BattleController"), "s_instance");
        if (current != live) return true;
        if (axis_auto_guard.interrupted) return false;
        if (state == BattleStartupState::Failed) return false;
        const bool playing = ReadBox<bool>(*runtime, Call(current, "get_isPlaying"));
        if (!playing) return true;
        if ((controller && controller != current) ||
                (axis_auto_controller && axis_auto_controller != current)) {
            reason = "native_auto_controller_changed";
        } else {
            axis_auto_controller = current;
            const bool auto_active = ReadBox<bool>(*runtime, Call(current, "get_isAutoReplayOn"));
            bool natural_terminal = false;
            if (!auto_active) {
                // The original terminal result can be set before the outer
                // lifecycle poll, while get_isPlaying still reports true.
                // Do not confuse that transition with a fallback to hand input.
                const auto result = ReadBox<std::int32_t>(*runtime,
                    Token(current, native::MethodId::GetBattleResult));
                natural_terminal = result == Enum("Torappu.Battle", "BattleController+GameResult", "WIN") ||
                    result == Enum("Torappu.Battle", "BattleController+GameResult", "LOSE");
            }
            const auto observation = axis_auto_guard.Observe(true, auto_active, natural_terminal);
            if (observation == AxisNativeAutoObservation::interrupted) {
                reason = previously_active ? "native_auto_proxy_exited" : "native_auto_proxy_not_active";
            } else if (observation == AxisNativeAutoObservation::active && !previously_active) {
                AxisReceipt("auto_active",
                    before_tick ? "native_auto_seen_before_tick" : "native_auto_seen_after_tick");
            }
        }
    } catch (const std::exception&) {
        reason = "native_auto_proxy_observation_failed";
    }
    if (reason.empty()) return true;
    axis_auto_guard.interrupted = true;
    state = BattleStartupState::Failed;
    step = "axis_auto_interrupted";
    error = reason;
    // Reporting failure may itself lose the pipe/disk. Never allow another tick
    // to run as a local hand-input battle on that account.
    try { AxisReceipt("interrupted", reason); }
    catch (const std::exception&) {}
    return false;
}

void FinishAxisAuto() {
    if (!axis_auto_journal || !presentation_complete || axis_receipt_terminal) return;
    if (!axis_auto_guard.SawOnlyProxyWhenPlaying()) {
        AxisReceipt("interrupted", "native_auto_proxy_unconfirmed");
    } else {
        std::optional<std::int32_t> seed;
        try {
            seed = ReadBox<std::int32_t>(*runtime, Call(controller, "get_randomSeed"));
        } catch (const std::exception& e) {
            PlayerLog(log, "axis_seed_observation_error=" + std::string(e.what()));
        }
        const auto complete = std::all_of(axis_spawn_bindings.begin(), axis_spawn_bindings.end(),
            [](const auto& binding) { return binding.observed; });
        const auto reason = !complete ? "native_auto_missing_deployment_evidence" :
            (!seed ? "native_auto_seed_unobserved" : "native_auto_deployments_observed");
        AxisReceipt("finished", reason, nullptr, {}, {}, {}, seed);
    }
}

void PrepareOperationRecord() {
    record_decision = configuration.operation_record ? "playing" : "unavailable";
    record_error.clear();
    pending_operation_record.clear();
    replay_journal = nullptr;
    record_choice_query = nullptr;
    replay_seed.reset();
    recorded_duel_confirmation.reset();
    replay_duel_confirmation_frame.reset();
    duel_record_error.clear();
    capturing_duel_confirmation = false;
    axis_auto_journal.reset();
    axis_auto_guard = {};
    axis_auto_controller = nullptr;
    if (configuration.axis && configuration.axis->executor == AxisExecutor::NativeAuto) {
        try {
            PrepareAxisAutoJournal(*configuration.axis);
        } catch (const std::exception& exception) {
            const std::string_view issue(exception.what());
            AxisReceipt("unsupported", issue.starts_with("native_auto_") ? issue : "native_auto_payload_invalid");
            throw;
        }
        return;
    }
    if (!configuration.operation_record || !configuration.operation_record->use_record) return;
    const auto path = OperationPath();
    std::ifstream stream(path, std::ios::binary | std::ios::ate);
    if (!stream || stream.tellg() < 0 || stream.tellg() > 1048576) {
        throw std::runtime_error("无法读取本局作战记录，或记录超过 1 MiB");
    }
    const auto size = static_cast<std::size_t>(stream.tellg());
    std::string text(size, '\0');
    stream.seekg(0);
    if (!stream.read(text.data(), static_cast<std::streamsize>(size))) throw std::runtime_error("读取本局作战记录失败");
    auto* record = RecordJson(text);
    auto* run = RecordField(record, "run");
    const auto& expected = *configuration.operation_record;
    const auto schema = RecordText(record, "schema");
    if (schema != "arkrogue-operation-record-v1" ||
            RecordText(record, "stage_id") != configuration.stage_id ||
            RecordText(record, "source_manifest_sha256") != configuration.source_manifest_sha256 ||
            RecordText(run, "account_id") != expected.account_id || RecordText(run, "theme") != expected.theme ||
            RecordInteger(run, "start", 1, std::numeric_limits<std::int64_t>::max()) != expected.start) {
        throw std::runtime_error("作战记录不属于当前局、关卡或材料版本");
    }
    const bool duel = UsesDuelMode();
    if (auto* confirmation = OptionalRecordField(record, "duel_confirmation")) {
        if (!duel) throw std::runtime_error("当前战斗模式无法重放选敌确认");
        replay_duel_confirmation_frame = static_cast<std::uint32_t>(RecordInteger(
            confirmation, "frame", 0, std::numeric_limits<std::uint32_t>::max()));
    } else {
        if (duel) {
            throw std::runtime_error("这份狭路相逢记录缺少选敌确认，请手动作战后重新保存");
        }
    }
    auto* journal = RecordField(record, "journal");
    const auto projected = ProjectRecordJournal(journal);
    replay_seed = static_cast<std::int32_t>(RecordInteger(journal, "randomSeed",
        std::numeric_limits<std::int32_t>::min(), std::numeric_limits<std::int32_t>::max()));
    replay_journal = DeserializeOriginalJournal(projected);
}

std::int32_t SessionBattleSeed() const {
    return replay_seed.value_or(configuration.seed);
}

void BindReplayInput(Object* input, Object* player) {
    if (axis_auto_journal) {
        try {
            auto* level = runtime->GetField<Object*>(input, "levelData");
            if (!level) throw std::runtime_error("native_auto_level_missing");
            CompileAxisAutoJournal(player, level);
            runtime->SetField(input, "isAutoBattle", true);
            SetValue(input, "autoBattleJournal", replay_journal);
            for (const auto& action : configuration.axis->actions) {
                AxisReceipt("journal_bound", "native_auto_journal_not_execution_evidence", &action);
            }
        } catch (const std::exception& exception) {
            const std::string_view issue(exception.what());
            AxisReceipt("unsupported", issue.starts_with("native_auto_") ? issue : "native_auto_journal_bind_failed");
            throw std::runtime_error("native_auto_journal_bind_failed: " + std::string(issue));
        }
        return;
    }
    if (!replay_journal) return;
    runtime->SetField(input, "isAutoBattle", true);
    SetValue(input, "autoBattleJournal", replay_journal);
}

void CloseRecordPrompt() {
    if (record_prompt && IsAlive(record_prompt)) {
        Static(Type("UnityEngine", "Object", "UnityEngine.CoreModule"), "Destroy", {record_prompt});
    }
    record_prompt = nullptr;
    record_prompt_text = nullptr;
}

void OpenRecordPrompt() {
    auto* values = ExecuteLua(R"lua(
local U, UI = CS.UnityEngine, CS.UnityEngine.UI
local function node(name, parent)
  local go = U.GameObject(name, typeof(U.RectTransform))
  if parent then go.transform:SetParent(parent.transform, false) end
  return go
end
local function rect(go, x, y, w, h)
  local t = go.transform
  t.anchorMin, t.anchorMax = U.Vector2(.5,.5), U.Vector2(.5,.5)
  t.anchoredPosition, t.sizeDelta = U.Vector2(x,y), U.Vector2(w,h)
end
local function label(parent, value, x, y, w, h, size)
  local go = node('文字', parent); rect(go,x,y,w,h)
  local text = go:AddComponent(typeof(UI.Text))
  text.text, text.fontSize, text.color = value, size, U.Color.white
  text.alignment, text.raycastTarget = U.TextAnchor.MiddleCenter, false
  return text
end
local root = node('ArkRogue 保存作战记录')
local canvas = root:AddComponent(typeof(U.Canvas))
canvas.renderMode, canvas.sortingOrder = U.RenderMode.ScreenSpaceOverlay, 300
local scaler = root:AddComponent(typeof(UI.CanvasScaler))
scaler.uiScaleMode, scaler.referenceResolution = UI.CanvasScaler.ScaleMode.ScaleWithScreenSize, U.Vector2(1280,720)
root:AddComponent(typeof(UI.GraphicRaycaster))
local mask = node('遮罩',root)
mask.transform.anchorMin, mask.transform.anchorMax = U.Vector2.zero, U.Vector2.one
mask.transform.offsetMin, mask.transform.offsetMax = U.Vector2.zero, U.Vector2.zero
local shade = mask:AddComponent(typeof(UI.Image)); shade.color, shade.raycastTarget = U.Color(0,0,0,.72), true
local panel = node('确认',root); rect(panel,0,0,600,290)
local background = panel:AddComponent(typeof(UI.Image)); background.color, background.raycastTarget = U.Color(.07,.11,.10,1), true
local title = label(panel,'保存本次作战记录？',0,92,550,44,26)
local body = label(panel,'保存后可在本局关卡页面使用代理作战。\n已有记录将被本次记录覆盖。',0,20,550,90,20)
__ark_operation_record_choice = 0
local function button(value,x,choice)
  local go = node(value,panel); rect(go,x,-92,240,48)
  local image = go:AddComponent(typeof(UI.Image)); image.color, image.raycastTarget = U.Color(.15,.28,.24,1), true
  local control = go:AddComponent(typeof(UI.Button)); control.targetGraphic = image
  control.onClick:AddListener(function() __ark_operation_record_choice = choice end)
  return label(go,value,0,0,240,48,22)
end
local yes, no = button('保存',-135,1), button('不保存',135,2)
return root,body,title,yes,no
)lua");
    const auto root = runtime->Root(values);
    try {
        record_prompt = Keep(runtime->ArrayGetValue(values, 0));
        record_prompt_text = Keep(runtime->ArrayGetValue(values, 1));
        for (std::size_t i = 1; i < 5; ++i) {
            auto* text = runtime->ArrayGetValue(values, i);
            Call(text, "set_font", {inspection_font});
        }
    } catch (...) { runtime->Unroot(root); throw; }
    runtime->Unroot(root);
}

bool DecideOperationRecord(bool save) {
    if (state != BattleStartupState::Finished || !presentation_complete || record_decision != "pending") return false;
    if (!save) {
        pending_operation_record.clear();
        record_error.clear();
        record_decision = "discarded";
        CloseRecordPrompt();
        return true;
    }
    try {
        if (pending_operation_record.empty()) {
            if (!duel_record_error.empty()) throw std::runtime_error(duel_record_error);
            if (UsesDuelMode() && !recorded_duel_confirmation) {
                throw std::runtime_error("本场没有可保存的选敌确认");
            }
            auto* journal = Keep(Token(controller, native::MethodId::AchieveBattleJournal));
            if (!journal) throw std::runtime_error("原版未返回本场操作记录");
            const auto projected = ProjectRecordJournal(RecordJson(RecordValueJson(journal)), recorded_duel_confirmation);
            const auto& run = *configuration.operation_record;
            std::string confirmation;
            if (recorded_duel_confirmation) {
                confirmation = ",\"duel_confirmation\":{\"frame\":" +
                    std::to_string(recorded_duel_confirmation->frame) + "}";
            }
            pending_operation_record = "{\"schema\":" + QuoteJson("arkrogue-operation-record-v1") + ",\"run\":{\"account_id\":" +
                QuoteJson(run.account_id) + ",\"start\":" + std::to_string(run.start) + ",\"theme\":" + QuoteJson(run.theme) +
                "},\"stage_id\":" + QuoteJson(configuration.stage_id) + ",\"source_manifest_sha256\":" +
                QuoteJson(configuration.source_manifest_sha256) + ",\"saved_utc\":" + QuoteJson(UtcNow()) +
                ",\"journal\":" + projected + confirmation + "}\n";
        }
        if (pending_operation_record.size() > 1048576) throw std::runtime_error("作战记录超过 1 MiB，未覆盖已有记录");
        const auto path = OperationPath();
        std::filesystem::create_directories(path.parent_path());
        auto temporary = path;
        temporary += L".tmp";
        try {
            std::ofstream output(temporary, std::ios::binary | std::ios::trunc);
            if (!output || !output.write(pending_operation_record.data(), static_cast<std::streamsize>(pending_operation_record.size()))) {
                throw std::runtime_error("写入作战记录失败，已有记录保持不变");
            }
            output.close();
            if (!output || !MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
                throw std::runtime_error("发布作战记录失败，已有记录保持不变");
            }
        } catch (...) {
            std::error_code ignored;
            std::filesystem::remove(temporary, ignored);
            throw;
        }
        operation_record_path = Utf8(path);
        record_error.clear();
        record_decision = "saved";
        pending_operation_record.clear();
        CloseRecordPrompt();
        return true;
    } catch (const std::exception& exception) {
        record_error = exception.what();
        if (record_prompt_text) Call(record_prompt_text, "set_text", {String("保存失败：" + record_error + "\n可以重试保存，或选择不保存。")});
        return false;
    }
}

void PollRecordDecision() {
    if (!configuration.operation_record || !presentation_complete) return;
    if (record_decision == "playing") {
        record_decision = "pending";
        OpenRecordPrompt();
        step = "await_operation_record_decision";
    }
    if (record_decision != "pending") return;
    if (!record_choice_query) {
        record_choice_query = String("local v = __ark_operation_record_choice or 0; __ark_operation_record_choice = 0; return v == 1, v == 2");
    }
    auto* values = Token(lua_environment, native::MethodId::ExecuteLuaString,
        {record_choice_query, lua_chunk_name, nullptr});
    const auto root = runtime->Root(values);
    std::int32_t choice = 0;
    try {
        if (ReadBox<bool>(*runtime, runtime->ArrayGetValue(values, 0))) choice = 1;
        else if (ReadBox<bool>(*runtime, runtime->ArrayGetValue(values, 1))) choice = 2;
    } catch (...) { runtime->Unroot(root); throw; }
    runtime->Unroot(root);
    if (choice == 1 || choice == 2) DecideOperationRecord(choice == 1);
}
