// Included in BattleStartup::Impl. A table lookup is independent of the
// external JSON used to select a stage, including shared normal/challenge maps.
std::string standard_receipt;
std::int32_t standard_difficulty = 0;
std::size_t standard_skipped_stories = 0;

// Keep the action and its scheduled time. In the Unity loop even a read story
// yields once before the next item. Leave its validity intact and suppress
// the presentation through the normal story query while the battle runs.
void PrepareStandardFragment(Object* actions) {
    if (!actions) return;
    auto values = ReferenceElements(actions);
    if (values.empty()) return;
    auto* element = runtime->ArrayElementClass(runtime->GetObjectClass(actions));
    auto* kind = runtime->FieldClass(element, "actionType");
    const auto story = runtime->GetStaticField<std::int32_t>(kind, "STORY");
    const auto tutorial = runtime->GetStaticField<std::int32_t>(kind, "TUTORIAL");
    for (std::size_t i = 0; i < values.size(); ++i) {
        auto* action = values[i];
        if (!action) continue;
        const auto value = runtime->GetField<std::int32_t>(action, "actionType");
        if (value != story && value != tutorial) continue;
        if (runtime->GetField<bool>(action, "blockFragment"))
            throw std::runtime_error("Standard stage requires a blocking tutorial");
        ++standard_skipped_stories;
        if (client_clock || AlignedClock()) continue;
        auto* copy = CloneLevelPart(action);
        runtime->SetField(copy, "isValid", false);
        runtime->ArraySetValue(actions, i, copy);
    }
}

void PopulateStandardStage(Object* input) {
    step = "verify_standard_stage";
    auto* table = Keep(Static(Type("Torappu", "StageDB"), "get_data"));
    auto* stages = runtime->GetField<Object*>(table, "stages");
    auto* row = Keep(Call(stages, "get_Item", {String(configuration.stage_id)}));
    if (!row) throw std::runtime_error("Standard stage missing in native StageDB");
    auto text = [&](const char* key) {
        return runtime->ReadString(runtime->GetField<Object*>(row, key));
    };
    const auto group = runtime->GetField<std::int32_t>(row, "diffGroup");
    const auto difficulty = runtime->GetField<std::int32_t>(row, "difficulty");
    const auto* key = configuration.standard_type.c_str();
    const auto expected_type = runtime->GetStaticField<std::int32_t>(
        runtime->FieldClass(runtime->GetObjectClass(row), "stageType"), key);
    if (text("stageId") != configuration.stage_id || text("levelId") != configuration.level_id ||
        text("code") != configuration.stage_code || difficulty != configuration.difficulty ||
        group != *configuration.standard_group ||
        runtime->GetField<std::int32_t>(row, "stageType") != expected_type ||
        runtime->GetField<bool>(row, "isPredefined") || runtime->GetField<bool>(row, "isStoryOnly"))
        throw std::runtime_error("Standard stage differs from native StageDB or requires a custom squad");
    auto* stage = Keep(Token(nullptr, native::MethodId::CreateStageInfo, {row}));
    if (!stage) throw std::runtime_error("BattleStageInfo.Create returned null");
    SetValue(input, "stageInfo", stage);
    runtime->SetField(input, "diffGroup", group);
    standard_difficulty = ReadBox<std::int32_t>(*runtime, Call(input, "GetFinalDifficulty"));
}

void ConfirmStandardStage() {
    auto* mode = Keep(Call(controller, "get_gameMode"));
    if (!mode || ReadBox<std::uint8_t>(*runtime, Call(mode, "get_gameModeType")) !=
        runtime->GetStaticField<std::uint8_t>(Type("Torappu.Battle", "GameModeMeta+GameModeType"), "DEFAULT"))
        throw std::runtime_error("Standard stage did not start in DEFAULT mode");
    const bool deterministic = ReadBox<bool>(*runtime,
        Static(Type("Torappu.Battle", "BattleController"), "get_isDeterministic"));
    if (deterministic == client_clock)
        throw std::runtime_error("Standard stage did not adopt the experiment clock");
    if (client_clock && (!screen_clock ||
        ReadBox<float>(*runtime, Static(Type("UnityEngine", "Time", "UnityEngine.CoreModule"),
                                       "get_captureDeltaTime")) != client_delta))
        throw std::runtime_error("Standard stage did not adopt the Unity loop interval");
    auto* level = Keep(Call(controller, "get_levelData"));
    auto* options = Keep(runtime->GetFieldValue(level, "options"));
    const auto life = runtime->GetField<std::int32_t>(options, "maxLifePoint");
    const auto cost = runtime->GetField<std::int32_t>(options, "initialCost");
    const auto limit = runtime->GetField<std::int32_t>(options, "characterLimit");
    standard_receipt = ",\n\"standard\":{\"mode\":\"DEFAULT\",\"game_tag\":\"default\"," +
        std::string(client_clock ? "\"deterministic\":false,\"client_clock\":true," : "\"deterministic\":true,") +
        (AlignedClock() ? "\"aligned_clock\":true," : "") +
        "\"stage_id\":" +
        QuoteJson(configuration.stage_id) + ",\"level_id\":" + QuoteJson(configuration.level_id) +
        ",\"difficulty\":" + std::to_string(configuration.difficulty) +
        ",\"diff_group\":" + std::to_string(*configuration.standard_group) +
        ",\"final_difficulty\":" + std::to_string(standard_difficulty) +
        ",\"max_life\":" + std::to_string(life) + ",\"initial_cost\":" + std::to_string(cost) +
        ",\"skipped_story_actions\":" + std::to_string(standard_skipped_stories) +
        ",\"character_limit\":" + std::to_string(limit) + "}";
}
