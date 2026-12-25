// 本文件在 Battle::Impl 内包含，集中处理本场关卡副本的宝箱布局。
std::vector<Object*> ReferenceElements(Object* array) {
    std::vector<Object*> values;
    if (array == nullptr) return values;
    const auto count = ReadBox<std::int32_t>(*runtime, Call(array, "get_Length"));
    for (std::int32_t i = 0; i < count; ++i) values.push_back(Keep(runtime->ArrayGetValue(array, i)));
    return values;
}

void ReplaceReferences(Object* owner, std::string_view field, std::string_view type,
                       const std::vector<Object*>& values) {
    auto* result = Keep(runtime->NewArray(Type("Torappu", type), values.size()));
    for (std::size_t i = 0; i < values.size(); ++i) runtime->ArraySetValue(result, i, values[i]);
    SetReference(owner, field, result);
}

void CopyBoxEnemy(Object* level, Object* donor, std::string_view key) {
    bool found = false;
    for (const auto field : {"enemyDbRefs", "enemies"}) {
        const auto id_field = std::string_view(field) == "enemies" ? "key" : "id";
        auto values = ReferenceElements(runtime->GetField<Object*>(level, field));
        if (std::any_of(values.begin(), values.end(), [&](auto* e) {
            return e != nullptr && OptionalString(runtime->GetField<Object*>(e, id_field)) == key;
        })) {found = true; continue;}
        for (auto* entry : ReferenceElements(runtime->GetField<Object*>(donor, field))) {
            if (entry == nullptr || OptionalString(runtime->GetField<Object*>(entry, id_field)) != key) continue;
            values.push_back(entry);
            ReplaceReferences(level, field, std::string_view(field) == "enemies" ?
                "LevelData+EnemyData" : "LevelData+EnemyDataDbReference", values);
            found = true;
            break;
        }
    }
    if (!found) throw std::runtime_error("Original box branch enemy is absent: " + std::string(key));
}

Object* CopyLevelBranches(Object* level) {
    auto* original = runtime->GetField<Object*>(level, "branches");
    auto* result = NewField(level, "branches");
    if (original != nullptr) {
        auto* iterator = Keep(Call(original, "GetEnumerator"));
        while (ReadBox<bool>(*runtime, Call(iterator, "MoveNext"))) {
            auto* pair = Keep(Call(iterator, "get_Current"));
            auto* key = Keep(Call(pair, "get_Key"));
            auto* value = Keep(Call(pair, "get_Value"));
            Call(result, "set_Item", {key, value});
        }
        Call(iterator, "Dispose");
    }
    SetReference(level, "branches", result);
    return result;
}

void ImportBoxBranch(Object* level, Object* donor, Object* token, Object* branches,
                     const EntryStateInput::Box& box, std::size_t ordinal) {
    if (box.branch_id.empty()) return;
    const auto branch_key = "ark_player_box_" + std::to_string(ordinal);
    auto* source = runtime->GetField<Object*>(donor, "branches");
    if (source == nullptr) throw std::runtime_error("Original box branch table is missing");
    auto* branch = CloneLevelPart(Keep(Call(source, "get_Item", {String(box.branch_id)})));
    auto routes = ReferenceElements(runtime->GetField<Object*>(level, "extraRoutes"));
    const auto donor_routes = ReferenceElements(runtime->GetField<Object*>(donor, "extraRoutes"));
    std::map<std::int32_t, std::int32_t> remapped;
    auto* phases = CloneLevelArray(branch, "phases");
    const auto original_phases = ReferenceElements(phases);
    for (std::size_t i = 0; i < original_phases.size(); ++i) {
        if (original_phases[i] == nullptr) continue;
        auto* phase = CloneLevelPart(original_phases[i]);
        runtime->ArraySetValue(phases, i, phase);
        auto* actions = CloneLevelArray(phase, "actions");
        const auto original_actions = ReferenceElements(actions);
        for (std::size_t a = 0; a < original_actions.size(); ++a) {
            if (original_actions[a] == nullptr) continue;
            auto* action = CloneLevelPart(original_actions[a]);
            runtime->ArraySetValue(actions, a, action);
            if (runtime->GetField<std::int32_t>(action, "actionType") != 0) continue;
            const auto key = OptionalString(runtime->GetField<Object*>(action, "key"));
            if (key.empty()) throw std::runtime_error("Original box branch spawn action has no enemy key");
            CopyBoxEnemy(level, donor, key);
            const auto route_index = runtime->GetField<std::int32_t>(action, "routeIndex");
            if (route_index < 0 || static_cast<std::size_t>(route_index) >= donor_routes.size() ||
                donor_routes[route_index] == nullptr) {
                throw std::runtime_error("Original box branch route is invalid");
            }
            if (!remapped.contains(route_index)) {
                auto* route = CloneLevelPart(donor_routes[route_index]);
                runtime->SetField(route, "startPosition", LevelGridPosition{box.row, box.col});
                if (box.source_level_id != configuration.level_id) {
                    // 跨地图模板仅含等待控制点；目标采用本地图最近的原版地面路线终点。
                    auto best = std::numeric_limits<std::int32_t>::max();
                    bool target_found = false;
                    for (auto* candidate : ReferenceElements(runtime->GetField<Object*>(level, "routes"))) {
                        if (candidate == nullptr || runtime->GetField<std::int32_t>(candidate, "motionMode") != 0) continue;
                        auto end = runtime->GetField<LevelGridPosition>(candidate, "endPosition");
                        const auto distance = std::abs(end.row-box.row) + std::abs(end.col-box.col);
                        if (distance >= best) continue;
                        best = distance; target_found = true;
                        runtime->SetField(route, "endPosition", end);
                    }
                    if (!target_found) throw std::runtime_error("Box branch has no original ground destination in this map");
                }
                remapped[route_index] = static_cast<std::int32_t>(routes.size());
                routes.push_back(route);
            }
            runtime->SetField(action, "routeIndex", remapped.at(route_index));
        }
    }
    ReplaceReferences(level, "extraRoutes", "RouteData", routes);
    Call(branches, "set_Item", {String(branch_key), branch});
    auto* overrides = runtime->GetField<Object*>(token, "overrideSkillBlackboard");
    if (overrides == nullptr) throw std::runtime_error("Original box does not expose a skill blackboard");
    auto* copied_overrides = New(Type("Torappu", "Blackboard"));
    const auto count = ReadBox<std::int32_t>(*runtime, Call(overrides, "get_Count"));
    bool assigned = false;
    for (std::int32_t i = 0; i < count; ++i) {
        auto* pair = Keep(Call(overrides, "get_Item", {&i}));
        if (OptionalString(runtime->GetField<Object*>(pair, "key")) == "branch_id") {
            SetText(pair, "valueStr", branch_key);
            assigned = true;
        }
        // List values are boxed on return. Add takes the unboxed copy.
        Call(copied_overrides, "Add", {runtime->Unbox(pair)});
    }
    if (!assigned) throw std::runtime_error("Original box does not expose a branch override");
    SetReference(token, "overrideSkillBlackboard", copied_overrides);
}

void ConfigureBoxes(Object* level) {
    if (!configuration.entry.boxes) return;
    auto* map_data = runtime->GetField<Object*>(level, "mapData");
    const auto width = ReadBox<std::int32_t>(*runtime, Call(map_data, "get_width"));
    const auto height = ReadBox<std::int32_t>(*runtime, Call(map_data, "get_height"));
    std::set<std::string> aliases;
    for (const auto field : {"predefines", "hardPredefines"}) {
        auto* source = runtime->GetField<Object*>(level, field);
        if (source == nullptr) continue;
        auto* copy = CloneLevelPart(source);
        SetReference(level, field, copy);
        std::vector<Object*> retained;
        for (auto* token : ReferenceElements(runtime->GetField<Object*>(source, "tokenInsts"))) {
            if (token != nullptr) {
                auto* inst = Keep(runtime->GetFieldValue(token, "inst"));
                const auto key = OptionalString(runtime->GetField<Object*>(inst, "characterKey"));
                if (configuration.entry.replaced_box_types.contains(key)) {
                    auto* alias = runtime->GetField<Object*>(token, "alias");
                    if (alias != nullptr) aliases.insert(OptionalString(alias));
                    continue;
                }
            }
            retained.push_back(token);
        }
        ReplaceReferences(copy, "tokenInsts", "LevelData+PredefinedData+PredefinedCharacter", retained);
    }
    for (auto* wave : ReferenceElements(runtime->GetField<Object*>(level, "waves"))) {
        if (wave == nullptr) continue;
        for (auto* fragment : ReferenceElements(runtime->GetField<Object*>(wave, "fragments"))) {
            if (fragment == nullptr) continue;
            std::vector<Object*> retained;
            for (auto* action : ReferenceElements(runtime->GetField<Object*>(fragment, "actions"))) {
                auto* key = action == nullptr ? nullptr : runtime->GetField<Object*>(action, "key");
                if (key == nullptr || !aliases.contains(OptionalString(key))) retained.push_back(action);
            }
            ReplaceReferences(fragment, "actions", "LevelData+WaveData+FragmentData+ActionData", retained);
        }
    }
    auto* predefines = runtime->GetField<Object*>(level, "predefines");
    if (predefines == nullptr) {
        predefines = NewField(level, "predefines"); SetReference(level, "predefines", predefines);
    }
    auto tokens = ReferenceElements(runtime->GetField<Object*>(predefines, "tokenInsts"));
    auto* branches = CopyLevelBranches(level);
    for (std::size_t i = 0; i < configuration.entry.boxes->size(); ++i) {
        const auto& box = (*configuration.entry.boxes)[i];
        if (box.row < 0 || box.row >= height || box.col < 0 || box.col >= width) {
            throw std::runtime_error("Box position is outside the selected map");
        }
        auto* donor = Keep(Static(Type("Torappu.Battle", "LevelUtils"), "LoadLevel", {String(box.source_level_id)}));
        if (donor == nullptr) throw std::runtime_error("Original box template level is unavailable");
        auto* predefined = runtime->GetField<Object*>(donor, box.source_field);
        Object* original = nullptr;
        if (predefined != nullptr) for (auto* candidate : ReferenceElements(runtime->GetField<Object*>(predefined, "tokenInsts"))) {
            if (candidate == nullptr) continue;
            auto* alias = runtime->GetField<Object*>(candidate, "alias");
            if (alias != nullptr && OptionalString(alias) == box.source_alias) {
                original = candidate;
                break;
            }
        }
        if (original == nullptr) throw std::runtime_error("Original box template alias is unavailable");
        auto* instance = Keep(runtime->GetFieldValue(original, "inst"));
        if (OptionalString(runtime->GetField<Object*>(instance, "characterKey")) != box.type) {
            throw std::runtime_error("Original box template type does not match input");
        }
        auto* token = CloneLevelPart(original);
        runtime->SetField(token, "position", LevelGridPosition{box.row,box.col});
        runtime->SetField(token, "hidden", false);
        SetText(token, "alias", "ark_player_box_" + std::to_string(i));
        ImportBoxBranch(level, donor, token, branches, box, i);
        tokens.push_back(token);
    }
    ReplaceReferences(predefines, "tokenInsts", "LevelData+PredefinedData+PredefinedCharacter", tokens);
}
