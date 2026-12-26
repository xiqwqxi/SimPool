#include "battle.h"
#include "screen_pose.h"
#include "axis_auto_contract.h"
#include "battle_deployment.h"
#include "battle_inspection.h"
#include "battle_events.h"

#include "il2cpp.h"
#include "native_bindings.h"
#include "configuration.h"
#include "bootstrap.h"

#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <cstring>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <functional>
#include <initializer_list>
#include <limits>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace ark {
namespace {

const char* FailurePluginTypeName(std::string_view topic_id) noexcept {
    if (topic_id == "rogue_6") return "UIRoguelikePluginRL06";
    return nullptr;
}

using il2cpp::Class;
using il2cpp::Object;


constexpr ULONGLONG kResourceGatherTimeoutMs = 120000;

std::string Utf8(const std::filesystem::path& path) {
    const auto bytes = path.generic_u8string();
    return {reinterpret_cast<const char*>(bytes.data()), bytes.size()};
}

std::filesystem::path UnityResourceRoot(const std::filesystem::path& root) {
    // Unity's asset-bundle loader can fail on long paths even when the host can read them.
    auto value = root.native();
    const auto size = GetShortPathNameW(root.c_str(), nullptr, 0);
    if (size != 0) {
        std::wstring alias(size, L'\0');
        const auto written = GetShortPathNameW(root.c_str(), alias.data(), size);
        if (written != 0 && written < size && written < value.size()) {
            alias.resize(written);
            value = std::move(alias);
        }
    }
    if (value.starts_with(L"\\\\?\\UNC\\")) {
        value.replace(0, 8, L"\\\\");
    } else if (value.starts_with(L"\\\\?\\")) {
        value.erase(0, 4);
    }
    return value;
}

template <typename T>
T ReadBox(il2cpp::Runtime& runtime, Object* value) {
    if (value == nullptr) {
        throw std::runtime_error("Original method returned null instead of a value");
    }
    T result{};
    std::memcpy(&result, runtime.Unbox(value), sizeof(result));
    return result;
}

}  // namespace

struct BattleStartup::Impl {
    HANDLE log = nullptr;
    il2cpp::Runtime* runtime = nullptr;
    BattleStartupState state = BattleStartupState::Idle;
    BattleConfiguration configuration;
    HANDLE axis_receipts = INVALID_HANDLE_VALUE;
    std::uint64_t axis_receipt_session = 0;
    bool axis_receipt_terminal = false;
    std::optional<ManualAxisCursor> manual_axis;
    std::vector<AxisAction> manual_paused_actions;
    std::size_t manual_queue_index = 0;
    struct AxisSpawnBinding {
        const AxisAction* action;
        std::uint32_t card_uid;
        std::int32_t direction;
        std::optional<std::uint32_t> accepted_frame;
        bool observed = false;
        bool refused = false;
    };
    std::vector<AxisSpawnBinding> axis_spawn_bindings;

    ~Impl() { CloseAxisReceipts(); }

    void CloseAxisReceipts() noexcept {
        if (axis_receipts != INVALID_HANDLE_VALUE) {
            CloseHandle(axis_receipts);
            axis_receipts = INVALID_HANDLE_VALUE;
        }
    }

    void OpenAxisReceipts() {
        CloseAxisReceipts();
        manual_axis.reset();
        manual_paused_actions.clear();
        manual_queue_index = 0;
        axis_spawn_bindings.clear();
        axis_receipt_session = 0;
        axis_receipt_terminal = false;
        const auto& axis = *configuration.axis;
        const auto path = records_directory / "axis" / axis.attempt_id / "native.jsonl";
        std::filesystem::create_directories(path.parent_path());
        // An attempt ID is single-use. Never append to a previous run or replace its evidence.
        axis_receipts = CreateFileW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, nullptr,
                                    CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (axis_receipts == INVALID_HANDLE_VALUE) {
            throw std::runtime_error("Cannot create new axis receipt stream");
        }
    }

    void AxisReceipt(std::string_view status, std::string_view reason,
                     const AxisAction* action = nullptr,
                     std::optional<std::uint32_t> accepted_frame = {},
                     std::optional<std::uint32_t> consumed_frame = {},
                     std::optional<std::uint32_t> effect_frame = {},
                     std::optional<std::int32_t> effective_seed = {}) {
        if (axis_receipts == INVALID_HANDLE_VALUE || axis_receipt_terminal) return;
        const auto& axis = *configuration.axis;
        auto row = "{\"attempt_id\":" + QuoteJson(axis.attempt_id) +
            ",\"executor\":" + QuoteJson(AxisExecutorName(axis.executor)) +
            ",\"axis_sha256\":" + QuoteJson(axis.axis_sha256) +
            ",\"input_sha256\":" + QuoteJson(axis.input_sha256) +
            ",\"status\":" + QuoteJson(status) + ",\"reason\":" + QuoteJson(reason) +
            ",\"pid\":" + std::to_string(GetCurrentProcessId());
        if (axis_receipt_session) row += ",\"session\":" + std::to_string(axis_receipt_session);
        if (effective_seed) row += ",\"effective_seed\":" + std::to_string(*effective_seed);
        if (action) {
            const auto value = [](std::optional<std::uint32_t> frame) {
                return frame ? std::to_string(*frame) : std::string("null");
            };
            row += ",\"action_id\":" + QuoteJson(action->action_id) +
                ",\"requested_frame\":" + std::to_string(action->frame) +
                ",\"accepted_frame\":" + value(accepted_frame) +
                ",\"consumed_frame\":" + value(consumed_frame) +
                ",\"effect_frame\":" + value(effect_frame);
        }
        row += "}\n";
        DWORD written = 0;
        if (!WriteFile(axis_receipts, row.data(), static_cast<DWORD>(row.size()), &written, nullptr) ||
                written != static_cast<DWORD>(row.size()) || !FlushFileBuffers(axis_receipts)) {
            CloseAxisReceipts();
            throw std::runtime_error("Cannot persist the local axis receipt");
        }
        if (status == "finished" || status == "interrupted" || status == "unsupported") {
            axis_receipt_terminal = true;
            CloseAxisReceipts();
        }
    }

    void InterruptAxis(std::string_view reason) noexcept {
        try { AxisReceipt("interrupted", reason); }
        catch (...) { CloseAxisReceipts(); }
    }
    PreparedResources prepared_resources;
    std::filesystem::path records_directory;
    std::string record_identity;
    std::string session_started_utc;
    ULONGLONG session_started_ms = 0;
    std::uint64_t last_recorded_session = 0;
    std::string last_record_path;
    std::string_view last_recorded_outcome;
    std::string request_error;
    std::string step = "idle";
    std::string error;
    std::filesystem::path data_directory;
    enum class RootLifetime { Environment, Session, Cleanup };
    RootLifetime root_lifetime = RootLifetime::Environment;
    std::vector<il2cpp::RootHandle> environment_roots;
    std::vector<Object*> environment_objects;
    std::vector<il2cpp::RootHandle> session_roots;
    std::vector<il2cpp::RootHandle> cleanup_roots;
    Object* game_flow = nullptr;
    Object* pool_template = nullptr;
    Object* pool_root = nullptr;
    Object* presentation_query = nullptr;
    Object* lua_chunk_name = nullptr;
    Object* cleanup_wait = nullptr;
    Object* cleanup_wrapped_routine = nullptr;
    Object* cleanup_operation = nullptr;
    Object* sweep_in_flight = nullptr;
    bool cleanup_running = false;
    bool environment_ready = false;
    bool presentation_services_ready = false;
    bool presentation_complete = false;
    const bool result_only = GetEnvironmentVariableW(L"ARKROGUE_EXPERIMENT", nullptr, 0) != 0;
    BattleEvents events;
    il2cpp::ManagedFrame managed_frame;
    bool failure_confirmation_ready = false;
    bool restart_after_cleanup = false;
    std::uint64_t session_number = 0;
    std::uint64_t update_number = 0;
    std::uint64_t cleanup_requested_at = 0;
    ULONGLONG cleanup_started_ms = 0;
    std::size_t cleanup_step = 0;
    Object* global_initializer = nullptr;
    Object* lua_environment = nullptr;
    Object* controller = nullptr;
    Object* prepared_input = nullptr;
    Object* inspection_original_level = nullptr;
    Object* collector = nullptr;
    Object* pool_asset_loader = nullptr;
    Object* gather_wait = nullptr;
    Object* gather_wrapped_routine = nullptr;
    Object* scene_operation = nullptr;
    ULONGLONG gather_started_ms = 0;
    bool gather_running = false;
    bool finish_hook_installed = false;
    bool seed_hook_installed = false;
    bool random_target_hook_installed = false;
    bool random_targets_confirmed = false;
    bool battle_input_ready = false;
    bool opening_confirmed = false;
    std::size_t service_step = 0;
    std::size_t table_index = 0;
    std::size_t input_step = 0;

    Object* KeepEnvironment(Object* object) {
        if (object != nullptr && std::find(environment_objects.begin(),
                environment_objects.end(), object) == environment_objects.end()) {
            environment_roots.push_back(runtime->Root(object));
            environment_objects.push_back(object);
        }
        return object;
    }

    Object* Keep(Object* object) {
        if (root_lifetime == RootLifetime::Environment) {
            return KeepEnvironment(object);
        }
        if (object != nullptr) {
            auto& handles = root_lifetime == RootLifetime::Session ? session_roots : cleanup_roots;
            handles.push_back(runtime->Root(object));
        }
        return object;
    }

    void ReleaseRoots(std::vector<il2cpp::RootHandle>& handles) {
        for (auto iterator = handles.rbegin(); iterator != handles.rend(); ++iterator) {
            runtime->Unroot(*iterator);
        }
        handles.clear();
    }

    bool IsAlive(Object* object) const {
        if (object == nullptr) return false;
        return ReadBox<bool>(*runtime, Static(
            Type("UnityEngine", "Object", "UnityEngine.CoreModule"), "op_Implicit", {object}));
    }

    Class* Type(std::string_view namesp, std::string_view name,
                std::string_view image = "Assembly-CSharp") const {
        return runtime->FindClass(namesp, name, image);
    }

    Object* Call(Object* object, std::string_view name,
                 std::initializer_list<void*> arguments = {}) const {
        std::vector<void*> values(arguments);
        return runtime->Call(object, name, values);
    }

    Object* Static(Class* type, std::string_view name,
                   std::initializer_list<void*> arguments = {}) const {
        std::vector<void*> values(arguments);
        return runtime->CallStatic(type, name, values);
    }

    Object* Token(Object* object, native::MethodId binding,
                  std::initializer_list<void*> arguments = {}) const {
        std::vector<void*> values(arguments);
        return runtime->Call(object, runtime->FindBoundMethod(binding), values);
    }

    Object* Instance(std::string_view namesp, std::string_view name,
                     std::string_view image = "Assembly-CSharp") {
        auto* result = Static(Type(namesp, name, image), "get_instance");
        if (result == nullptr) {
            throw std::runtime_error("Original singleton is unavailable: " +
                                     std::string(namesp) + "." + std::string(name));
        }
        return Keep(result);
    }

    Object* String(std::string_view value) {
        return Keep(runtime->NewString(value));
    }

    std::string OptionalString(Object* value) {
        return value == nullptr ? std::string{} : runtime->ReadString(value);
    }

    Object* New(Class* type, bool construct = true) {
        return Keep(runtime->New(type, construct));
    }

    Object* NewField(Object* owner, std::string_view field, bool construct = true) {
        return New(runtime->FieldClass(runtime->GetObjectClass(owner), field), construct);
    }

    void SetReference(Object* owner, std::string_view field, Object* value) const {
        runtime->SetField(owner, field, value);
    }

    void SetText(Object* owner, std::string_view field, std::string_view value) {
        SetReference(owner, field, String(value));
    }

    void SetValue(Object* owner, std::string_view field, Object* boxed) const {
        const auto size = runtime->ValueSize(runtime->GetObjectClass(boxed));
        runtime->SetField(owner, field, runtime->Unbox(boxed), size);
    }

    void EmptyCollection(Object* owner, std::string_view field) {
        SetReference(owner, field, NewField(owner, field));
    }

    std::int32_t Enum(std::string_view namesp, std::string_view name,
                      std::string_view member,
                      std::string_view image = "Assembly-CSharp") const {
        return runtime->GetStaticField<std::int32_t>(Type(namesp, name, image), member);
    }

    Object* PersistentBundleKey(Object* name) {
        return Token(nullptr, native::MethodId::ResolveBundleOriginName, {Call(name, "ToLower")});
    }

    // Only the file inventory changes here; the original name/dependency index
    // and loaded bundle records retain their process lifetime.
    Object* BuildPersistentInventory(const PreparedResources& resources, Object* lookup = nullptr) {
        auto* persistent_info = New(Type("Torappu.Resource", "PersistentResInfo"));
        SetText(persistent_info, "manifestName", resources.manifest_name);
        SetText(persistent_info, "manifestVersion", resources.manifest_format);
        auto* packages = NewField(persistent_info, "abInfos");
        SetReference(persistent_info, "abInfos", packages);
        EmptyCollection(persistent_info, "delete");

        const auto bundle_directory = resources.resource_root / "PersistentData" / "Bundles";
        if (!std::filesystem::is_regular_file(bundle_directory / PathFromUtf8(resources.manifest_name))) {
            throw std::runtime_error("Prepared current resource manifest is missing");
        }
        constexpr std::string_view prefix = "Arknights_Data/PersistentData/Bundles/";
        for (const auto& [relative, hash] : resources.file_hashes) {
            (void)hash;
            if (!relative.starts_with(prefix)) continue;
            const auto name = relative.substr(prefix.size());
            const auto extension = PathFromUtf8(name).extension();
            if (extension != L".ab" && extension != L".bin") continue;
            const auto bytes = std::filesystem::file_size(bundle_directory / PathFromUtf8(name));
            if (bytes > static_cast<std::uintmax_t>(std::numeric_limits<std::int64_t>::max())) {
                throw std::runtime_error("Prepared bundle size exceeds Int64");
            }
            auto* info = New(Type("Torappu.Resource", "HotUpdateInfo+ABInfo"), false);
            SetText(info, "name", name);
            const auto size = static_cast<std::int64_t>(bytes);
            runtime->SetField(info, "abSize", size);
            runtime->SetField(info, "totalSize", size);
            Call(packages, "Add", {runtime->Unbox(info)});
            if (lookup != nullptr) {
                auto* key = PersistentBundleKey(String(name));
                Call(lookup, "set_Item", {key, runtime->Unbox(info)});
            }
        }
        return persistent_info;
    }

    void InitializeResourcePaths() {
        // Only Unity sees the link. Verification and resource deltas keep the canonical store.
        const auto& verified_root = prepared_resources.resource_root;
        const auto link = data_directory.parent_path() / L"resources";
        std::error_code link_error;
        const auto& access_root = link.native().size() < verified_root.native().size() &&
            std::filesystem::equivalent(link, verified_root, link_error) ? link : verified_root;
        const auto unity_root = UnityResourceRoot(access_root);
        auto* paths = Type("Torappu", "RuntimePaths", "Torappu.Common");
        auto* streaming = String(Utf8(unity_root / "StreamingAssets"));
        auto* persistent = String(Utf8(unity_root / "PersistentData"));
        runtime->SetStaticField(paths, "s_streamingAssetsPath", streaming);
        runtime->SetStaticField(paths, "s_persistentDataPath", persistent);
        runtime->SetStaticField(paths, "s_persistentRootPath", persistent);

        auto* persistent_info = BuildPersistentInventory(prepared_resources);
        runtime->SetStaticField(Type("Torappu.Resource", "PersistentResInfoEntry"),
                                "s_info", persistent_info);

        // 读取真实底包清单；原版用它与离线转换清单比较启动必备包。
        auto* streaming_entry = Instance("Torappu.Resource", "StreamingHotUpdateInfo");
        // 原版 _Path 的缓存独立于 RuntimePaths，在首次读取前绑定共享清单。
        SetText(streaming_entry, "m_path", Utf8(unity_root /
            "StreamingAssets" / "AB" / "Windows" / "hot_update_list.json"));
        Object* streaming_info = nullptr;
        Object* streaming_error = nullptr;
        if (!ReadBox<bool>(*runtime, Call(streaming_entry, "GetOrLoadImmediately",
                                          {&streaming_info, &streaming_error})) ||
            streaming_info == nullptr) {
            throw std::runtime_error("Original streaming hot-update manifest could not be read");
        }
        Keep(streaming_info);

        auto* options = Instance("Torappu.Resource", "ResourceOptions", "Torappu.Common");
        const auto mode = Enum("Torappu.Resource", "ResourceOptions+Mode", "PRODUCTION",
                               "Torappu.Common");
        runtime->SetField(options, "_mode", mode);
        Static(Type("Torappu.Resource", "ResourceManagerEntry"), "SetImplementation");
        Static(Type("Torappu.Resource", "ResourceManager", "Torappu.Common"), "InitIfNot");
        auto* manager = Instance("Torappu.Resource.AB", "ABResourceManager");
        auto* router = Call(manager, "get_router");
        // Fixed-version GenerateStreamingResPath reads Application directly (45171).
        // Bind the original router's actual roots before any ordinary asset request.
        Call(router, "set_streamingResPath", {String(Utf8(
            unity_root / "StreamingAssets" / "AB" / "Windows"))});
        Call(router, "set_persistentResPath", {String(Utf8(
            unity_root / "PersistentData" / "Bundles"))});
        if (!ReadBox<bool>(*runtime, Call(manager, "get_inited"))) {
            throw std::runtime_error("Original ABResourceManager did not initialize");
        }
        if (Call(manager, "get_resManifest") == nullptr) {
            throw std::runtime_error("Original ABResourceManager did not load a resource manifest");
        }
        if (runtime->GetField<bool>(manager, "isStreamingManifest")) {
            throw std::runtime_error(
                "Original resource validation rejected the prepared current manifest and selected the base manifest");
        }
    }

    Object* EnsurePersistentService(Class* type, std::string_view qualified_name,
                                    std::string_view object_name) {
        auto* existing = runtime->GetStaticField<Object*>(type, "s_instance");
        if (existing != nullptr) {
            return Keep(existing);
        }
        auto* game_object_type = Type("UnityEngine", "GameObject", "UnityEngine.CoreModule");
        auto* services = New(game_object_type);
        Call(services, "set_name", {String(object_name)});
        auto* reflection_type = Static(Type("System", "Type", "mscorlib"),
                                       "GetType", {String(qualified_name)});
        if (reflection_type == nullptr) {
            throw std::runtime_error("Unity service reflection type is unavailable: " +
                                     std::string(qualified_name));
        }
        // 固定原版 GameObject.Internal_AddComponentWithType(System.Type)。
        auto* component = Keep(Token(services, native::MethodId::AddComponent,
                                      {reflection_type}));
        if (component == nullptr) {
            throw std::runtime_error("Unity did not create the service: " +
                                     std::string(qualified_name));
        }
        Static(Type("UnityEngine", "Object", "UnityEngine.CoreModule"),
               "DontDestroyOnLoad", {services});
        if (runtime->GetStaticField<Object*>(type, "s_instance") != component) {
            throw std::runtime_error("Unity service Awake did not register the singleton: " +
                                     std::string(qualified_name));
        }
        return component;
    }

    void InitializeGlobalInterfaces() {
        // 宿主已替换原版 Awake，阻断其 SDK、崩溃上报和热更新初始化。
        global_initializer = EnsurePersistentService(Type("Torappu", "GlobalInitializerAndUpdater"),
            "Torappu.GlobalInitializerAndUpdater, Assembly-CSharp", "ArkRoguePlayer.PublicServices");
        Call(global_initializer, "_InitAPPDefaultCulture");
        Static(Type("Torappu", "GlobalInitializerAndUpdater"), "_SetInstanceToBaseAssemblies",
               {global_initializer});

        game_flow = EnsurePersistentService(Type("Torappu", "GameFlowController"),
            "Torappu.GameFlowController, Assembly-CSharp", "ArkRoguePlayer.SceneFlow");

        auto* time = Instance("Torappu", "TimeManager", "Torappu.Common");
        auto* time_options = New(Type("Torappu", "TimeManager+Options", "Torappu.Common"), false);
        // 同 SHA 原版 _DoInitInAwake 在 0x181ba5b25/2d 传入这两个值。
        runtime->SetField(time_options, "maxDeltaTimeRate", std::int32_t{15});
        runtime->SetField(time_options, "roughLogicRate", std::int32_t{30});
        Call(time, "Init", {runtime->Unbox(time_options)});

        auto* dynamic = Instance("Torappu.Config", "DynamicConfig");
        if (!ReadBox<bool>(*runtime, Call(dynamic, "Load"))) {
            throw std::runtime_error("Original DynamicConfig.Load failed");
        }
    }

    bool LoadNextTable() {
        struct Table {
            std::string_view namesp;
            std::string_view name;
        };
        static constexpr std::array tables{
            Table{"Torappu", "CharacterDB"}, Table{"Torappu", "CharMetaDB"},
            Table{"Torappu", "CharMasterDB"},
            Table{"Torappu", "CharPatchDB"}, Table{"Torappu", "FavorDB"},
            Table{"Torappu", "BattleUniEquipDB"},
            Table{"Torappu", "SkillDB"}, Table{"Torappu", "RangeDB"},
            Table{"Torappu", "SkinDB"}, Table{"Torappu", "EnemyDB"},
            Table{"Torappu", "EnemyHandBookDB"},
            Table{"Torappu", "TokenDB"},
            Table{"Torappu", "UniEquipDB"}, Table{"Torappu.Battle", "BattleMiscDB"},
            Table{"Torappu.Battle", "LevelScriptDB"}, Table{"Torappu", "StageDB"},
            Table{"Torappu", "CharWordDB"}, Table{"Torappu", "HandbookInfoDB"},
            Table{"Torappu.Audio.Middleware.Data", "TorappuAudioDB"},
            Table{"Torappu.Battle", "BuffDB"}, Table{"Torappu.Battle", "BuffTemplateDB"},
            Table{"Torappu.Battle", "EPBreakBuffDB"}, Table{"Torappu", "GameDataConstsDB"},
            Table{"Torappu", "InitTextDB"}, Table{"Torappu", "MainTextDB"},
            Table{"Torappu", "DisplayMetaDB"},
        };
        if (table_index == tables.size()) {
            return true;
        }
        const auto& entry = tables[table_index];
        step = "load_table:" + std::string(entry.name);
        const bool measure_gc = entry.name == "BuffTemplateDB";
        auto* gc = measure_gc ? Type("System", "GC", "mscorlib") : nullptr;
        bool force_collection = false;
        std::int32_t generation = 0;
        const auto heap_bytes = [&] {
            return ReadBox<std::int64_t>(*runtime, Static(gc, "GetTotalMemory", {&force_collection}));
        };
        const auto collections = [&] {
            return ReadBox<std::int32_t>(*runtime, Static(gc, "CollectionCount", {&generation}));
        };
        const auto heap_before = measure_gc ? heap_bytes() : 0;
        const auto collections_before = measure_gc ? collections() : 0;
        const auto started = GetTickCount64();
        auto* table = Instance(entry.namesp, entry.name);
        if (!ReadBox<bool>(*runtime, Static(Type("Torappu.DB", "DBLoader"), "LoadTable", {table}))) {
            throw std::runtime_error("Original DBLoader.LoadTable failed: " + std::string(entry.name));
        }
        if (measure_gc) {
            StartupTiming(log, step, started, " heap_before_bytes=" + std::to_string(heap_before) +
                " heap_after_bytes=" + std::to_string(heap_bytes()) +
                " gen0_collections=" + std::to_string(collections() - collections_before));
        } else {
            StartupTiming(log, step, started);
        }
        ++table_index;
        return table_index == tables.size();
    }

    void LoadServiceTables() {
        const auto started = GetTickCount64();
        while (!LoadNextTable()) {}
        StartupTiming(log, "load_service_tables_done", started);
    }

    void ExportScenePairs(const std::filesystem::path& path) {
        step = "export_scene_pairs";
        auto* data = Keep(Static(Type("Torappu.Battle", "BattleMiscDB"), "get_data"));
        auto* pairs = data == nullptr ? nullptr : Keep(runtime->GetField<Object*>(data, "levelScenePairs"));
        if (pairs == nullptr) {
            throw std::runtime_error("Original BattleMiscDB.levelScenePairs is unavailable");
        }
        auto* serialized = Keep(Token(nullptr, native::MethodId::SerializeJson, {pairs}));
        const auto pairs_json = runtime->ReadString(serialized);
        if (pairs_json.empty() || pairs_json.front() != '{' || pairs_json.back() != '}') {
            throw std::runtime_error("Original BattleMiscDB.levelScenePairs serialization failed");
        }
        const auto document = "{\"schema\":\"arkrogue-runtime-scene-pairs-v1\",\"material_version\":" +
            QuoteJson(prepared_resources.material_version) + ",\"pairs\":" + pairs_json + "}\n";
        std::filesystem::create_directories(path.parent_path());
        auto temporary = path;
        temporary += L".tmp";
        try {
            std::ofstream output(temporary, std::ios::binary | std::ios::trunc);
            output.write(document.data(), static_cast<std::streamsize>(document.size()));
            output.close();
            if (!output) throw std::runtime_error("Writing scene_pairs_output failed");
            if (!MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
                throw std::runtime_error("Publishing scene_pairs_output failed, Windows error " + std::to_string(GetLastError()));
            }
        } catch (...) {
            std::error_code ignored;
            std::filesystem::remove(temporary, ignored);
            throw;
        }
    }

    Object* inspection_font = nullptr;

    void InitializeFonts(Object* holder) {
        if (runtime->GetField<Object*>(holder, "_fontSel") == nullptr) {
            throw std::runtime_error("Original SceneFontHolder has no prepared FontSelect");
        }
        auto* game_object = Keep(Call(holder, "get_gameObject"));
        if (game_object == nullptr) {
            throw std::runtime_error("Original SceneFontHolder has no GameObject");
        }
        Static(Type("UnityEngine", "Object", "UnityEngine.CoreModule"),
               "DontDestroyOnLoad", {game_object});
        for (const auto name : {"NotoSansHans-Medium", "Novecentowide-Normal", "AEwide"}) {
            Object* font = nullptr;
            if (!ReadBox<bool>(*runtime, Call(holder, "TryGetFont", {String(name), &font})) ||
                font == nullptr) {
                throw std::runtime_error("Original SceneFontHolder could not resolve font: " +
                                         std::string(name));
            }
            Keep(font);
            if (std::string_view(name) == "NotoSansHans-Medium") inspection_font = font;
        }
    }

    Object* ReflectionType(std::string_view qualified_name) {
        auto* result = Keep(Static(Type("System", "Type", "mscorlib"),
                                  "GetType", {String(qualified_name)}));
        if (result == nullptr) {
            throw std::runtime_error("Original service type is unavailable: " +
                                     std::string(qualified_name));
        }
        return result;
    }

    Object* Component(Object* game_object, std::string_view qualified_name) {
        auto* component = Keep(Token(game_object, native::MethodId::GetComponent,
            {ReflectionType(qualified_name)}));
        if (component == nullptr) {
            throw std::runtime_error("Original service root has no component: " +
                                     std::string(qualified_name));
        }
        return component;
    }

    void PreparePoolRoot() {
        auto* objects = Type("UnityEngine", "Object", "UnityEngine.CoreModule");
        if (pool_template == nullptr) {
            bool include_inactive = true;
            auto* original_pool = Keep(Static(objects, "FindObjectOfType",
                {ReflectionType("Torappu.ObjectPool.PoolManager, Assembly-CSharp"),
                 &include_inactive}));
            if (original_pool == nullptr) {
                throw std::runtime_error("Prepared original pool service root is missing");
            }
            pool_root = Keep(Call(original_pool, "get_gameObject"));
            if (ReadBox<bool>(*runtime, Call(pool_root, "get_activeSelf"))) {
                throw std::runtime_error("Original pool template must be captured before activation");
            }
            // 克隆未激活原配置，避免模板触发 Awake 或参加单例查找。
            pool_template = KeepEnvironment(Token(nullptr, native::MethodId::Instantiate, {pool_root}));
            if (pool_template == nullptr) {
                throw std::runtime_error("Original pool service template could not be cloned");
            }
            Call(pool_template, "set_name", {String("ArkRoguePlayer.BattleServices.Template")});
            Static(objects, "DontDestroyOnLoad", {pool_template});
        } else {
            pool_root = Keep(Token(nullptr, native::MethodId::Instantiate, {pool_template}));
            if (pool_root == nullptr) {
                throw std::runtime_error("Original pool service root could not be recreated");
            }
        }
        Static(objects, "DontDestroyOnLoad", {pool_root});
        bool active = true;
        Call(pool_root, "SetActive", {&active});
    }

    Object* ActivatePreparedRoot(std::string_view qualified_name) {
        auto* reflection_type = Static(Type("System", "Type", "mscorlib"),
                                       "GetType", {String(qualified_name)});
        if (reflection_type == nullptr) {
            throw std::runtime_error("Prepared battle service reflection type is unavailable: " +
                                     std::string(qualified_name));
        }
        bool include_inactive = true;
        auto* component = Keep(Static(Type("UnityEngine", "Object", "UnityEngine.CoreModule"),
            "FindObjectOfType", {reflection_type, &include_inactive}));
        if (component == nullptr) {
            throw std::runtime_error("Prepared original battle service is missing: " +
                                     std::string(qualified_name));
        }
        auto* transform = Call(component, "get_transform");
        auto* root = Call(transform, "get_root");
        auto* game_object = Keep(Call(root, "get_gameObject"));
        if (game_object == nullptr) {
            throw std::runtime_error("Prepared original battle service has no root GameObject: " +
                                     std::string(qualified_name));
        }
        Static(Type("UnityEngine", "Object", "UnityEngine.CoreModule"),
               "DontDestroyOnLoad", {game_object});
        bool active = true;
        Call(game_object, "SetActive", {&active});
        return component;
    }

    void EnsurePersistentPresentationServices() {
        if (presentation_services_ready) return;
        step = "initialize_persistent_presentation_services";
        ActivatePreparedRoot("Torappu.UI.RuntimeAtlasManager, Torappu.Common");
        auto* atlas = KeepEnvironment(Instance("Torappu.UI", "RuntimeAtlasManager", "Torappu.Common"));
        if (runtime->GetField<Object*>(atlas, "m_imageDict") == nullptr ||
            runtime->GetField<Object*>(atlas, "m_commandBuffer") == nullptr) {
            throw std::runtime_error("Original RuntimeAtlasManager did not initialize after activation");
        }
        // 原版退出代理经 UIPopupWindow 显示确认框，保留完整配置和相机。
        auto* popup = KeepEnvironment(ActivatePreparedRoot("Torappu.UI.UIPopupWindow, Assembly-CSharp"));
        auto* dialogs = runtime->GetField<Object*>(popup, "_dialogPrefabs");
        auto* camera = runtime->GetField<Object*>(popup, "_uiCamera");
        if (!dialogs || runtime->ArrayLength(dialogs) != 2 || !camera ||
                !runtime->IsInstance(runtime->ArrayGetValue(dialogs, 0), Type("Torappu.UI", "UIJudgeDialog")) ||
                runtime->GetField<Object*>(popup, "_dialogContainer") == nullptr) {
            throw std::runtime_error("Original common confirmation dialog configuration is unavailable");
        }
        auto* camera_object = KeepEnvironment(Call(camera, "get_gameObject"));
        Static(Type("UnityEngine", "Object", "UnityEngine.CoreModule"),
               "DontDestroyOnLoad", {camera_object});
        step = "initialize_original_battle_command_service";
        auto* avg = ActivatePreparedRoot("Torappu.AVG.AVG, Assembly-CSharp");
        auto* avg_controller = runtime->GetStaticField<Object*>(
            Type("Torappu.AVG", "AVGController"), "s_instance");
        if (runtime->GetStaticField<Object*>(Type("Torappu.AVG", "AVG"), "s_instance") != avg ||
            avg_controller == nullptr) {
            throw std::runtime_error("Original AVG service did not create its configured command controller");
        }
        KeepEnvironment(avg_controller);
        KeepEnvironment(avg);
        if (runtime->GetField<Object*>(avg, "_variableConfig") == nullptr ||
            runtime->GetField<Object*>(avg_controller, "m_contextStateService") == nullptr ||
            runtime->GetField<Object*>(avg_controller, "m_components") == nullptr ||
            runtime->GetField<Object*>(avg_controller, "m_eventPool") == nullptr) {
            throw std::runtime_error("Original AVG service did not finish variable and command initialization");
        }
        auto* avg_transform = Call(avg_controller, "get_transform");
        auto* avg_root = Call(avg_transform, "get_root");
        auto* avg_root_object = Keep(Call(avg_root, "get_gameObject"));
        // 保留原版控制器的空闲禁用状态，只持久化，不主动显示剧情界面。
        Static(Type("UnityEngine", "Object", "UnityEngine.CoreModule"),
               "DontDestroyOnLoad", {avg_root_object});
        collector = KeepEnvironment(ActivatePreparedRoot("Torappu.Battle.ResourceCollector, Assembly-CSharp"));
        presentation_services_ready = true;
    }

    void PrepareBattleServices() {
        step = "activate_original_battle_services";
        // 新根正常 Awake/OnInit 会读取已绑定的新输入，并执行 BattleInitializer 预处理。
        PreparePoolRoot();
        auto* font = Component(pool_root, "Torappu.SceneFontHolder, Assembly-CSharp");
        InitializeFonts(font);
        auto* pool = Component(pool_root, "Torappu.ObjectPool.PoolManager, Assembly-CSharp");
        if (runtime->GetStaticField<Object*>(runtime->GetObjectClass(pool), "s_instance") != pool) {
            throw std::runtime_error("Original PoolManager Awake did not register the live component");
        }
        pool_asset_loader = Keep(Call(pool, "get_assetLoader"));
        if (pool_asset_loader == nullptr) {
            throw std::runtime_error("Original PoolManager did not create its asset loader");
        }
        EnsurePersistentPresentationServices();
        // Gather 每次从此字段读取音频组件，再覆盖 handler 的本场音频引用。
        SetReference(collector, "_audioLoader",
            Component(pool_root, "Torappu.Battle.BattleAudioLoader, Assembly-CSharp"));
    }

    void PreloadRoguelikeTopicTableIfAvailable(Object* lookup) {
        if (mode_table_loaded || lookup == nullptr) return;
        auto* table = Instance("Torappu", "RoguelikeTopicDB");
        auto* config = Call(table, "GetConfig");
        if (config == nullptr) return;
        auto* asset_path = runtime->GetField<Object*>(config, "assetPath");
        if (asset_path == nullptr) return;
        auto* manager = Instance("Torappu.Resource.AB", "ABResourceManager");
        auto* bundle_map = runtime->GetField<Object*>(manager, "m_assetNameToBundleInfoMap");
        if (bundle_map == nullptr) return;
        Object* bundle_info = nullptr;
        if (!ReadBox<bool>(*runtime, Call(bundle_map, "TryGetValue", {asset_path, &bundle_info})) ||
            bundle_info == nullptr) {
            return;
        }
        auto* bundle_name = runtime->GetField<Object*>(bundle_info, "name");
        if (bundle_name == nullptr) return;
        if (!ReadBox<bool>(*runtime, Call(lookup, "ContainsKey", {PersistentBundleKey(bundle_name)}))) {
            return;
        }
        const auto previous_step = step;
        step = "preload_roguelike_topic_table";
        if (!ReadBox<bool>(*runtime, Static(Type("Torappu.DB", "DBLoader"), "LoadTable", {table}))) {
            throw std::runtime_error("Original RoguelikeTopicDB load failed");
        }
        mode_table_loaded = true;
        step = previous_step;
    }

    void InitializeVideo() {
        step = "initialize_original_video_service";
        auto* video = EnsurePersistentService(Type("Torappu.Video", "VideoManager"),
            "Torappu.Video.VideoManager, Assembly-CSharp", "ArkRoguePlayer.Video");
        // _LoadInitialAssetsImpl calls OnInitSDK after the tables, with false outside hot_update.
        bool init_scene = false;
        Call(video, "OnInitSDK", {&init_scene});
        if (!runtime->GetField<Object*>(video, "m_criWareInitializer") ||
                !runtime->GetField<Object*>(video, "m_errorHandler")) {
            throw std::runtime_error("Original VideoManager did not initialize its CriWare components");
        }
    }

    void InitializePresentationAndLua() {
        Static(Type("Torappu.I18N", "LocalizationPreference"), "ReloadConfig");
        auto* i18n = Instance("Torappu.I18N", "I18nUtils", "Torappu.Common");
        Call(i18n, "RegisterTextProvider", {Instance("Torappu", "InitTextDB")});
        Call(i18n, "RegisterTextProvider", {Instance("Torappu", "MainTextDB")});
        auto* string_map = Type("Torappu.I18N", "StringMap");
        Static(string_map, "LoadStringMap");
        auto* strings = runtime->GetStaticField<Object*>(string_map, "s_stringResDict");
        if (strings == nullptr ||
            ReadBox<std::int32_t>(*runtime, Call(strings, "get_Count")) <= 0) {
            throw std::runtime_error("Original StringMap did not load a nonempty string dictionary");
        }
        Static(Type("Torappu.UI", "UITextAspects", "Torappu.Common"), "BindToUGUI");
        Static(Type("Torappu.UI", "RuntimeAtlasManager", "Torappu.Common"), "NotifyConfigReady");
        Static(Type("Torappu.UI", "PunctuationRuleProvider", "Torappu.Common"), "EnsureInitialized");
        bool first_init = true;
        Static(Type("Torappu.Common", "TorappuPCInputHelper"), "Init", {&first_init});
        // 独立启动直接加载完整键位分组。原版首次启动路径只加载基础分组。
        auto* input_helper = Instance("Torappu.Common", "TorappuPCInputHelper");
        auto* keyboard = runtime->GetField<Object*>(input_helper, "keyLogic");
        bool initial_groups_only = false;
        Call(keyboard, "LoadData", {&initial_groups_only});

        // Lua 加载器查询此本地包类型与下载状态；不启动原版下载或版本更新流程。
        bool force_update_status_init = false;
        Static(Type("Torappu.Resource", "HotUpdateMgr"), "Init", {&force_update_status_init});
        Static(Type("Torappu.Lua", "LuaManager"), "InitIfNot");
        auto* lua_manager = Instance("Torappu.Lua", "LuaManager");
        lua_environment = Keep(Call(lua_manager, "get_luaEnv"));
        if (lua_environment == nullptr) {
            throw std::runtime_error("Original LuaManager did not create a Lua environment");
        }
        InstallLocalFinishHook();
        // 正常原版 Update 继续负责 TimeManager、Lua 和全局协程的逐帧更新。
        runtime->SetField(global_initializer, "m_isInited", true);
    }

    void InitializeAudio() {
        step = "initialize_original_audio_service";
        auto* data = Keep(Static(Type("Torappu.Audio.Middleware.Data", "TorappuAudioDB"),
                                 "get_data"));
        if (data == nullptr || runtime->GetField<Object*>(data, "battleVoice") == nullptr) {
            throw std::runtime_error("Original audio configuration has no battle voice settings");
        }
        auto* settings = Instance("Torappu.Setting", "SettingManager");
        auto hidden_bgm_setting = Enum("Torappu.Setting", "SettingConstVars+SettingType",
                                       "NO_BGM_WHEN_HIDE");
        if (Call(settings, "GetData", {&hidden_bgm_setting}) == nullptr) {
            throw std::runtime_error("Original audio setting defaults are unavailable");
        }
        auto* audio = EnsurePersistentService(Type("Torappu", "TorappuAudio"),
            "Torappu.TorappuAudio, Assembly-CSharp", "ArkRoguePlayer.Audio");
        if (runtime->GetField<Object*>(audio, "m_middleware") == nullptr) {
            throw std::runtime_error("Original audio service did not initialize its middleware");
        }
    }

    Object* ExecuteLua(std::string_view source) {
        auto* chunk = String(source);
        auto* name = String("ArkRoguePlayer.LocalBattle");
        // XLua.LuaEnv.DoString(string,string,LuaTable)，排除同参数数目的 byte[] 重载。
        return Token(lua_environment, native::MethodId::ExecuteLuaString,
                     {chunk, name, nullptr});
    }

    void InstallLocalFinishHook() {
        auto* plugin = Type("Torappu.Battle.UI", "UIController+Plugin");
        auto* finish_state = Type("Torappu.Battle.UI", "UIBattleFinishServiceState");
        auto* battle_util = Type("Torappu.Battle", "BattleUtil");
        if (runtime->GetStaticField<Object*>(plugin,
                "__Hotfix0_HookOnBattleFinishServiceStateEnter") != nullptr ||
                runtime->GetStaticField<Object*>(finish_state, "__Hotfix0_OnEnter") != nullptr) {
            throw std::runtime_error("Battle finish hook already has an owner");
        }
        if (runtime->GetStaticField<Object*>(battle_util,
                "__Hotfix0_GenRandomSeed") != nullptr) {
            throw std::runtime_error("Battle random seed hook already has an owner");
        }
        ExecuteLua("__ark_player_battle_lifecycle = { session = 0, complete = -1 }");
        presentation_query = String("return __ark_player_battle_lifecycle.complete == "
                                    "__ark_player_battle_lifecycle.session");
        lua_chunk_name = String("ArkRoguePlayer.PresentationComplete");
        // 终局状态先调用原版玩法插件，通用插件在结算服务前完成本地会话。
        finish_hook_installed = true;
        ExecuteLua(R"lua(
local ui = CS.Torappu.Battle.UI
local function complete_local()
  __ark_player_battle_lifecycle.complete = __ark_player_battle_lifecycle.session
end
local function finish_locally()
  complete_local()
  return true
end
xlua.hotfix(ui.UIController.Plugin, 'HookOnBattleFinishServiceStateEnter', finish_locally)
require('xlua.util').hotfix_ex(ui.UIBattleFinishServiceState,
  'OnEnter', function(self, lastState)
    local plugin = ui.UIController.instance.plugin
    if plugin ~= nil and not plugin:Equals(nil) then
      self:OnEnter(lastState)
      return
    end
    base(self):OnEnter(lastState)
    complete_local()
  end)
)lua");
        if (runtime->GetStaticField<Object*>(plugin,
                "__Hotfix0_HookOnBattleFinishServiceStateEnter") == nullptr ||
                runtime->GetStaticField<Object*>(finish_state, "__Hotfix0_OnEnter") == nullptr) {
            throw std::runtime_error("Local battle finish hook was not installed");
        }

        // 原版默认取系统 TickCount。仅固定这个入口，保留 ResetAll/ResetSeed 顺序。
        seed_hook_installed = true;
        ExecuteLua(R"lua(
xlua.hotfix(CS.Torappu.Battle.BattleUtil, 'GenRandomSeed', function()
    local battle = __ark_player_battle_lifecycle
    battle.observed_seed_session = battle.session
    battle.observed_seed = battle.seed
    return battle.observed_seed
end)
)lua");
        if (runtime->GetStaticField<Object*>(battle_util,
                "__Hotfix0_GenRandomSeed") == nullptr) {
            throw std::runtime_error("Fixed battle random seed hook was not installed");
        }
    }

    Object* ValidateCharacter(const OperatorInput& input, bool allow_selected_skin) {
        auto* base_id = String(input.base_id);
        auto* query = Keep(input.template_id.empty()
            ? Token(nullptr, native::MethodId::QueryCharacter, {base_id})
            : Token(nullptr, native::MethodId::QueryTemplateCharacter, {base_id, String(input.template_id)}));
        Object* character = nullptr;
        if (!ReadBox<bool>(*runtime, Token(nullptr, native::MethodId::GetCharacterData, {runtime->Unbox(query), &character})) || character == nullptr) {
            throw std::runtime_error("Original character query failed: " + input.id);
        }
        Keep(character);
        if (allow_selected_skin) {
            auto* chosen = String(input.skin_id);
            Object* data = nullptr;
            if (!ReadBox<bool>(*runtime, Call(Instance("Torappu", "SkinDB"), "TryGetCharSkin", {chosen, &data})) ||
                !data || runtime->ReadString(runtime->GetField<Object*>(Keep(data), "charId")) != input.base_id) {
                throw std::runtime_error("Selected skin does not belong to the original character: " + input.skin_id);
            }
            auto* template_id = runtime->GetField<Object*>(data, "tmplId");
            const auto skin_template = template_id ? runtime->ReadString(template_id) : std::string{};
            if (!skin_template.empty() && skin_template != input.template_id) {
                throw std::runtime_error("Selected skin does not belong to the original character template: " + input.skin_id);
            }
            return chosen;
        }
        auto phase = input.phase;
        Object* skin = nullptr;
        if (!ReadBox<bool>(*runtime, Token(nullptr, native::MethodId::PickBuiltinSkin, {runtime->Unbox(query), &phase, &skin})) || skin == nullptr ||
            runtime->ReadString(skin) != input.skin_id) {
            throw std::runtime_error("Frozen default skin differs from original selection: " + input.id);
        }
        return Keep(skin);
    }

    Object* CreateOperator(const OperatorInput& input,
                           std::int32_t player_instance, bool temporary = false) {
        auto* skin = ValidateCharacter(input, temporary);
        auto* result = New(Type("Torappu", "AdvancedCharacterInst"));
        auto* metadata = NewField(result, "inst", false);
        SetText(metadata, "characterKey", input.base_id);
        runtime->SetField(metadata, "level", input.level);
        runtime->SetField(metadata, "phase", input.phase);
        runtime->SetField(metadata, "potentialRank", input.potential_rank);
        runtime->SetField(metadata, "favorBattlePhase", input.favor_battle_phase);
        runtime->SetField(metadata, "playerInstId", player_instance);
        SetValue(result, "inst", metadata);
        runtime->SetField(result, "skillIndex", input.skill_index);
        runtime->SetField(result, "mainSkillLvl", input.skill_level);
        if (!input.template_id.empty()) SetText(result, "tmplId", input.template_id);
        SetReference(result, "skinId", skin);
        auto* equipment = Keep(runtime->NewArray(
            Type("Torappu", "CharacterData+UniqueEquipPair"), input.module ? 1 : 0));
        if (input.module) {
            auto* pair = New(Type("Torappu", "CharacterData+UniqueEquipPair"), false);
            SetText(pair, "key", input.module->id);
            runtime->SetField(pair, "level", input.module->level);
            Object* pack = nullptr;
            if (!ReadBox<bool>(*runtime, Token(nullptr, native::MethodId::GetEquipmentData,
                    {runtime->Unbox(pair), &pack})) || pack == nullptr) {
                throw std::runtime_error("Original module resource missing: " + input.module->id);
            }
            // 原版转换器按部件条件处理模组；CheckEquipValid=false 不拒绝装备对。
            Keep(pack);
            runtime->ArraySetValue(equipment, 0, pair);
        }
        SetReference(result, "uniEquipIds", equipment);
        auto* master_type = Type("Torappu", "CharacterData+MasterInfo");
        auto* masters = Keep(runtime->NewArray(master_type, input.battle_masters.size()));
        for (std::size_t index = 0; index < input.battle_masters.size(); ++index) {
            auto* master = New(master_type, false);
            SetText(master, "masterId", input.battle_masters[index].id);
            runtime->SetField(master, "level", input.battle_masters[index].level);
            runtime->ArraySetValue(masters, static_cast<std::int32_t>(index), master);
        }
        SetReference(result, "masterInfos", masters);
        return result;
    }

    void AddRelic(Object* list, Object* detail, const RelicInput& input, bool squad) {
        auto* item = New(Type("Torappu.UI.RoguelikeTopic", "RoguelikeTopicItemModel"), false);
        if (!ReadBox<bool>(*runtime, Token(nullptr, native::MethodId::GetRoguelikeItem, {String(configuration.topic_id), String(input.id), runtime->Unbox(item)})) ||
            runtime->GetField<std::int32_t>(item, "type") != (squad ? 12 : 9)) {
            throw std::runtime_error("Original roguelike item type mismatch: " + input.id);
        }
        auto* definitions = runtime->GetField<Object*>(detail, "relics");
        auto* definition = Keep(Call(definitions, "get_Item", {String(input.id)}));
        if (definition == nullptr) {
            throw std::runtime_error("Original relic definition is unavailable: " + input.id);
        }
        auto* buff = New(Type("Torappu.Battle", "BattleRoguelikeRelicBuff"), false);
        SetReference(buff, "relicData", definition);
        runtime->SetField(buff, "layer", input.layer);
        Call(list, "Add", {runtime->Unbox(buff)});
    }

    Object* RoguelikeTopicDetail() {
        auto* table = Keep(Static(Type("Torappu", "RoguelikeTopicDB"), "get_data"));
        auto* details = runtime->GetField<Object*>(table, "details");
        return Keep(Call(details, "get_Item", {String(configuration.topic_id)}));
    }

    void PopulateRelics(Object* input) {
        if (configuration.relics.empty() && !configuration.squad) return;
        auto* detail = RoguelikeTopicDetail();
        auto* list = runtime->GetField<Object*>(input, "relicBuffs");
        for (const auto& relic : configuration.relics) AddRelic(list, detail, relic, false);
        if (configuration.squad) AddRelic(list, detail, *configuration.squad, true);
    }

    Object* CreateBlackboard(const std::vector<BlackboardValueInput>& values, bool resolve_named_direction = true) {
        auto* result = New(Type("Torappu", "Blackboard"));
        auto* pair_type = Type("Torappu", "Blackboard+DataPair");
        for (const auto& value : values) {
            auto* pair = New(pair_type, false);
            auto number = value.value;
            const bool named_direction = resolve_named_direction && value.key == "direction" && value.value_string &&
                (*value.value_string == "UP" || *value.value_string == "RIGHT" ||
                 *value.value_string == "DOWN" || *value.value_string == "LEFT");
            if (named_direction) {
                number = static_cast<float>(Enum("Torappu", "SharedConsts+Direction", *value.value_string, "Torappu.Common"));
            }
            Token(pair, native::MethodId::ConstructBlackboardFloat, {String(value.key), &number});
            if (value.value_string && !named_direction) SetText(pair, "valueStr", *value.value_string);
            // DataPair 是值类型；原版集合接收未装箱的数据并处理引用写入。
            Call(result, "Add", {runtime->Unbox(pair)});
        }
        return result;
    }

    void PopulateOuterBuffs(Object* input, const std::vector<GeneratedEffectInput>& effects,
                            bool resolve_named_direction) {
        auto* list = runtime->GetField<Object*>(input, "outerBuffs");
        for (const auto& effect : effects) {
            auto* buff = New(Type("Torappu", "RoguelikeBuff"));
            SetText(buff, "key", effect.key);
            SetReference(buff, "blackboard", CreateBlackboard(effect.blackboard, resolve_named_direction));
            Call(list, "Add", {buff});
        }
    }

    std::vector<std::vector<BlackboardValueInput>> ResolveRuneTargets(
            const GeneratedEffectInput& effect, Object* level) {
        if (!effect.enemy_db_id) return {effect.blackboard};
        if (std::any_of(effect.blackboard.begin(), effect.blackboard.end(),
                [](const auto& value) { return value.key == "enemy"; })) {
            throw std::runtime_error("Generated rune mixes enemy DB identity and level alias");
        }
        std::vector<std::vector<BlackboardValueInput>> result;
        auto* enemies = runtime->GetField<Object*>(level, "enemies");
        if (enemies == nullptr) throw std::runtime_error("Original LevelData has no enemy array");
        std::set<std::string> seen;
        const auto count = ReadBox<std::int32_t>(*runtime, Call(enemies, "get_Length"));
        for (std::int32_t index = 0; index < count; ++index) {
            auto* enemy = Keep(runtime->ArrayGetValue(enemies, index));
            if (enemy == nullptr || OptionalString(runtime->GetField<Object*>(enemy, "key")) != *effect.enemy_db_id) continue;
            auto alias = OptionalString(Keep(Call(enemy, "get_keyInLevel")));
            if (alias.empty()) throw std::runtime_error("Original enemy has an empty level alias");
            if (!seen.insert(alias).second) continue;
            auto values = effect.blackboard;
            values.push_back({"enemy", 0, alias});
            result.push_back(std::move(values));
        }
        // 本关没有指定敌人时不生成该 Rune，避免空筛选作用于全部敌人。
        return result;
    }

    void PopulateRuneSelector(Object* rune, const RuneSelectorInput& input) {
        auto* selector = runtime->GetField<Object*>(rune, "selector");
        if (selector == nullptr) {
            selector = NewField(rune, "selector");
            SetReference(rune, "selector", selector);
        }
        for (const auto& [name, value] : input.integer_fields) runtime->SetField(selector, name, value);
        for (const auto& [name, value] : input.byte_fields) runtime->SetField(selector, name, value);
        for (const auto& [name, values] : input.filters) {
            auto* filter = values ? NewField(selector, name) : nullptr;
            if (values) {
                for (const auto& value : *values) Call(filter, "Add", {String(value)});
            }
            SetReference(selector, name, filter);
        }
    }

    Object* AddRune(Object* runes, std::string_view key, const std::vector<BlackboardValueInput>& blackboard,
                    bool resolve_named_direction) {
        auto* rune = New(Type("Torappu", "RuneData"));
        SetText(rune, "key", key);
        SetReference(rune, "blackboard", CreateBlackboard(blackboard, resolve_named_direction));
        Call(runes, "Add", {rune});
        return rune;
    }

    void PopulateRunes(Object* input, Object* level) {
        const bool generated = configuration.generated_effects && !configuration.generated_effects->runes.empty();
        if (!generated && !configuration.rune_packages) return;
        auto* holder = New(Type("Torappu", "RuneTable+PackedRuneInput"));
        auto* packages = NewField(holder, "runes");
        const auto new_package = [&]() {
            auto* package = New(Type("Torappu", "RuneTable+PackedRuneData"));
            auto* runes = NewField(package, "runes");
            SetReference(package, "runes", runes);
            Call(packages, "Add", {package});
            return std::pair{package, runes};
        };
        if (generated) {
            auto [package, runes] = new_package();
            SetText(package, "id", "arkrogue-background-effects");
            for (const auto& effect : configuration.generated_effects->runes) {
                for (const auto& values : ResolveRuneTargets(effect, level)) {
                    AddRune(runes, effect.key, values, true);
                }
            }
        }
        if (configuration.rune_packages) {
            for (const auto& selected : *configuration.rune_packages) {
                auto [package, runes] = new_package();
                SetReference(package, "id", selected.id ? String(*selected.id) : nullptr);
                SetReference(package, "mutexGroupKey", selected.mutex_group_key ? String(*selected.mutex_group_key) : nullptr);
                SetReference(package, "description", selected.description ? String(*selected.description) : nullptr);
                runtime->SetField(package, "points", selected.points);
                for (const auto& entry : selected.runes) {
                    auto* rune = AddRune(runes, entry.key, entry.blackboard, false);
                    if (entry.selector) PopulateRuneSelector(rune, *entry.selector);
                }
            }
        }
        SetReference(holder, "runes", packages);
        SetReference(input, "runeInput", holder);
    }

    std::uint32_t OperatorUniqueId(std::size_t operator_index, Object* player) {
        if (operator_index >= configuration.operators.size()) {
            throw std::runtime_error("Entry target slot is out of range of the configured roster");
        }
        auto instance = static_cast<std::int32_t>(operator_index + 1);
        bool character = true;
        bool assist = false;
        auto side = Enum("Torappu", "PlayerSide", "DEFAULT", "Torappu.Common");
        const auto uid = ReadBox<std::uint32_t>(*runtime, Token(nullptr, native::MethodId::GetPlayerCardId, {&instance, &character, &assist, &side}));
        auto* characters = runtime->GetField<Object*>(player, "characters");
        auto* selected = Keep(runtime->ArrayGetValue(characters, operator_index));
        if (runtime->GetField<std::uint32_t>(selected, "uniqueId") == uid) return uid;
        for (std::size_t index = 0; index < configuration.operators.size(); ++index) {
            auto* data = Keep(runtime->ArrayGetValue(characters, index));
            if (runtime->GetField<std::uint32_t>(data, "uniqueId") == uid) return uid;
        }
        throw std::runtime_error("Original entry target identity was not found in converted battle data: " +
            configuration.operators[operator_index].base_id);
    }

    void PopulateEntryState(Object* meta, Object* player) {
        if (const auto& inventory = configuration.topic_entry.scrap_inventory) {
            runtime->SetField(meta, "scrapInventoryCount", inventory->count);
            runtime->SetField(meta, "scrapInventoryLimit", inventory->limit);
            if (inventory->value) {
                runtime->SetField(meta, "scrapInventoryValue", *inventory->value);
            }
        }
        auto* emergency = runtime->GetField<Object*>(meta, "employCharDict");
        std::map<std::string, std::int32_t> emergency_counts;
        for (const auto& id : configuration.entry.emergency_operators) {
            ++emergency_counts[id];
        }
        for (const auto& [id, count] : emergency_counts) {
            std::int32_t value = count;
            Call(emergency, "Add", {String(id), &value});
        }
        if (configuration.entry.char_buffs.empty()) return;
        auto* detail = RoguelikeTopicDetail();
        auto* definitions = runtime->GetField<Object*>(detail, "charBuffData");
        auto* buffs = runtime->GetField<Object*>(meta, "charBuffs");
        for (const auto& input : configuration.entry.char_buffs) {
            auto* definition = Keep(Call(definitions, "get_Item", {String(input.id)}));
            if (definition == nullptr) throw std::runtime_error("Original character buff definition is unavailable: " + input.id);
            auto* buff = New(Type("Torappu", "RoguelikeGameCharBuffBattleData"), false);
            SetText(buff, "charBuffId", input.id);
            SetReference(buff, "buffs", runtime->GetField<Object*>(definition, "buffs"));
            auto* targets = NewField(buff, "charUniqueIds");
            SetReference(buff, "charUniqueIds", targets);
            for (const auto operator_index : input.operator_indices) {
                auto uid = OperatorUniqueId(operator_index, player);
                Call(targets, "Add", {&uid});
            }
            Call(buffs, "Add", {buff});
        }
    }

    void ConfigureRandomTargets(Object* player) {
        if (!configuration.entry.random_targets.empty() && !random_target_hook_installed) {
            auto* manager = Type("Torappu.Battle.Roguelike", "RoguelikeBattleManager");
            if (runtime->GetStaticField<Object*>(manager, "__Hotfix0_Init") != nullptr) {
                throw std::runtime_error("Original roguelike manager Init hook already has an owner");
            }
            random_target_hook_installed = true;
            // 原版 Init 完整执行后才替换缓存，保留随机流推进与其他初始化行为。
            ExecuteLua(R"lua(
local manager = CS.Torappu.Battle.Roguelike.RoguelikeBattleManager
xlua.private_accessible(manager)
xlua.private_accessible(CS.Torappu.Battle.Roguelike.Internal.CRandomTargetAttribute)
xlua.private_accessible(CS.Torappu.Battle.Roguelike.Internal.CRandomTargetAttributeRandomMulti)
require('xlua.util').hotfix_ex(manager, 'Init', function(self, ...)
  self:Init(...)
  local state = __ark_player_battle_lifecycle
  for _, choice in ipairs(state.randomTargets) do
    local input = self.m_input.relicBuffs[choice.relicIndex]
    local data = input.relicData.buffs[choice.featureIndex]
    assert(data.key == choice.key, 'Random target effect identity differs')
    local ordinal, expected = 0, 0
    for i = 0, self.m_input.relicBuffs.Count - 1 do
      local entry = self.m_input.relicBuffs[i]
      if entry.relicData == input.relicData and entry.layer == input.layer then
        expected = expected + 1
        if i <= choice.relicIndex then ordinal = ordinal + 1 end
      end
    end
    local matches = {}
    for i = 0, self.relics.Count - 1 do
      local relic = self.relics[i]
      if relic.data == data and relic.stackLayer == input.layer then
        matches[#matches + 1] = relic
      end
    end
    assert(#matches == expected and ordinal > 0, 'Random target relic instances differ')
    local cache = matches[ordinal].m_cachedCharacters
    local ids = choice.ids
    assert(cache ~= nil and cache.Count == #ids, 'Original random target count differs')
    local selected = {}
    for _, uid in ipairs(ids) do
      for j = 0, self.m_playerData.characters.Length - 1 do
        local character = self.m_playerData.characters[j]
        if character.uniqueId == uid then selected[#selected + 1] = character end
      end
    end
    assert(#selected == #ids, 'Configured target is not an original battle character')
    cache:Clear()
    for _, character in ipairs(selected) do cache:Add(character) end
    state.randomApplied = state.randomApplied + 1
  end
end)
)lua");
            if (runtime->GetStaticField<Object*>(manager, "__Hotfix0_Init") == nullptr) {
                throw std::runtime_error("Original random target initialization adapter was not installed");
            }
        }
        if (!random_target_hook_installed) return;
        std::string targets = "__ark_player_battle_lifecycle.randomTargets = {";
        for (const auto& choice : configuration.entry.random_targets) {
            targets += "{relicIndex=" + std::to_string(choice.relic_index) + ",featureIndex=" +
                std::to_string(choice.feature_index) + ",key=" + QuoteJson(choice.feature_key) + ",ids={";
            for (const auto operator_index : choice.operator_indices) {
                targets += std::to_string(OperatorUniqueId(operator_index, player)) + ",";
            }
            targets += "}},";
        }
        ExecuteLua(targets + "}; __ark_player_battle_lifecycle.randomApplied = 0");
    }

    void ConfirmRandomTargets() {
        if (random_targets_confirmed || configuration.entry.random_targets.empty()) return;
        auto* values = Keep(ExecuteLua("return __ark_player_battle_lifecycle.randomApplied == " +
            std::to_string(configuration.entry.random_targets.size())));
        if (values == nullptr || !ReadBox<bool>(*runtime, Keep(runtime->ArrayGetValue(values, 0)))) {
            throw std::runtime_error("Original random target cache adapter did not complete before battle readiness");
        }
        random_targets_confirmed = true;
    }

    Object* CreateRoguelikeInput(Object* in_params, Object* player) {
        auto* result = New(Type("Torappu.Battle.Roguelike", "RoguelikeInput"));
        EmptyCollection(result, "outerBuffs");
        EmptyCollection(result, "relicBuffs");
        EmptyCollection(result, "extraBuffs");
        PopulateRelics(result);
        if (configuration.generated_effects) {
            PopulateOuterBuffs(result, configuration.generated_effects->outer_buffs,
                               !configuration.generated_effects->original_entry);
        }
        PopulateOuterBuffs(result, configuration.topic_outer_buffs, false);
        runtime->SetField(result, "hp", configuration.hp);
        runtime->SetField(result, "maxHp", configuration.max_hp);
        runtime->SetField(result, "shield", configuration.shield);
        auto* meta = NewField(in_params, "roguelikeMeta", false);
        SetText(meta, "topicId", configuration.topic_id);
        runtime->SetField(meta, "mode", Enum("Torappu", "RoguelikeTopicMode", "NORMAL"));
        auto node_type = configuration.node_type;
        runtime->SetField(meta, "nodeType", node_type);
        auto* node = New(Type("Torappu", "RoguelikeDungeonNode"));
        Call(node, "set_originNodeType", {&node_type});
        auto* node_type_string = Keep(Call(node, "GetNodeTypeString"));
        if (node_type_string == nullptr) {
            throw std::runtime_error("Original roguelike node type string is unavailable");
        }
        SetReference(meta, "nodeTypeString", node_type_string);
        runtime->SetField(meta, "gold", configuration.gold);
        runtime->SetField(meta, "remainPopulation", configuration.remain_population);
        runtime->SetField(meta, "seed", configuration.seed);
        // 未配置的其他主题模块保留空集合；不从当前持有物品重建历史状态。
        for (const auto* field : {"tmpCharList", "charBuffs", "diceRoll", "boxInfo",
                                  "fragmentCarryCharUniqueList", "enemyHpInfo",
                                  "hasCandleHolderBuffCharDict", "employCharDict"}) {
            EmptyCollection(meta, field);
        }
        auto* enemy_hp = runtime->GetField<Object*>(meta, "enemyHpInfo");
        for (const auto& [id, ratio] : configuration.enemy_hp_ratios) {
            auto value = ratio;
            Call(enemy_hp, "Add", {String(id), &value});
        }
        auto* temporary_operators = runtime->GetField<Object*>(meta, "tmpCharList");
        for (const auto& op : configuration.temporary_operators) {
            Call(temporary_operators, "Add", {CreateOperator(op.character, op.player_instance_id, true)});
        }
        PopulateEntryState(meta, player);
        SetValue(result, "meta", meta);
        SetValue(in_params, "roguelikeMeta", meta);
        return result;
    }

    Object* CloneLevelPart(Object* source) {
        if (source == nullptr) throw std::runtime_error("Cannot clone missing original level data");
        return Keep(Call(source, "MemberwiseClone"));
    }

    Object* CloneLevelArray(Object* owner, std::string_view field) {
        auto* source = runtime->GetField<Object*>(owner, field);
        if (source == nullptr) return nullptr;
        auto* copy = Keep(Call(source, "Clone"));
        SetReference(owner, field, copy);
        return copy;
    }

    Object* PrepareScheduledLevel(Object* source) {
        // 只复制待改写的对象与数组；同进程重开不修改缓存中的原始关卡。
        auto* level = CloneLevelPart(source);
        auto* waves = CloneLevelArray(level, "waves");
        if (waves == nullptr) return level;
        std::set<std::string> applied;
        const auto length = [&](Object* array) {
            return array == nullptr ? 0 : ReadBox<std::int32_t>(*runtime, Call(array, "get_Length"));
        };
        for (std::int32_t w = 0; w < length(waves); ++w) {
            auto* wave = Keep(runtime->ArrayGetValue(waves, w));
            if (wave == nullptr) continue;
            wave = CloneLevelPart(wave);
            runtime->ArraySetValue(waves, w, wave);
            auto* fragments = CloneLevelArray(wave, "fragments");
            for (std::int32_t f = 0; f < length(fragments); ++f) {
                auto* fragment = Keep(runtime->ArrayGetValue(fragments, f));
                if (fragment == nullptr) continue;
                fragment = CloneLevelPart(fragment);
                runtime->ArraySetValue(fragments, f, fragment);
                auto* actions = CloneLevelArray(fragment, "actions");
                if (configuration.standard_group) {
                    PrepareStandardFragment(actions);
                    continue;
                }
                for (std::int32_t a = 0; a < length(actions); ++a) {
                    auto* original = Keep(runtime->ArrayGetValue(actions, a));
                    if (original == nullptr) continue;
                    const auto key = OptionalString(runtime->GetField<Object*>(original, "key"));
                    if (!IsSpecialEnemy(key)) continue;
                    const auto id = std::to_string(w) + ":" + std::to_string(f) + ":" + std::to_string(a);
                    const bool selected = configuration.entry.special_enemy_events.contains(id);
                    if (selected) applied.insert(id);
                    auto* random_group = runtime->GetField<Object*>(original, "randomSpawnGroupKey");
                    if (OptionalString(random_group).empty()) continue;
                    auto* action = CloneLevelPart(original);
                    runtime->ArraySetValue(actions, a, action);
                    if (!selected) runtime->SetField(action, "count", std::int32_t{0});
                    // 原版预处理器仅将非空 randomSpawnGroupKey 的动作纳入随机选择。
                    SetText(action, "randomSpawnGroupKey", "");
                    SetText(action, "randomSpawnGroupPackKey", "");
                }
            }
        }
        if (applied != configuration.entry.special_enemy_events) {
            throw std::runtime_error("Configured special enemy event is absent from original level");
        }
        return level;
    }

    #include "battle_boxes.inl"
    #include "battle_opening.inl"
    #include "battle_record.inl"
    #include "battle_manual_axis.inl"
    #include "battle_standard.inl"

    void PopulateBattleStage(Object* input) {
        if (configuration.standard_group) {
            PopulateStandardStage(input);
            return;
        }
        auto* stage = NewField(input, "stageInfo", false);
        SetText(stage, "stageId", configuration.stage_id);
        SetText(stage, "levelId", configuration.level_id);
        SetText(stage, "code", configuration.stage_code);
        SetText(stage, "name", configuration.stage_name);
        runtime->SetField(stage, "difficulty", configuration.difficulty);
        SetValue(input, "stageInfo", stage);
    }

    bool IsCrisisStage() const {
        const auto& stage = configuration.stage_id;
        return stage.starts_with("crisis_v2_") || stage.starts_with("level_rune_") ||
               stage.starts_with("tr_level_rune_");
    }

    // CC uses the normal cost manager and its own ordered runeInput. The
    // roguelike envelope in the lab request is only used for resource lookup.
    bool UsesDefaultBattleMode() const {
        return configuration.standard_group.has_value() || IsCrisisStage();
    }

    void PopulateGameMode(Object* input, Object* player, std::int32_t side) {
        auto* type = Type("Torappu.Battle", "GameModeMeta");
        auto* mode = New(type, false);
        if (!UsesDefaultBattleMode()) {
            auto* roguelike = CreateRoguelikeInput(input, player);
            runtime->SetField(mode, "modeType",
                runtime->GetStaticField<std::uint8_t>(
                    Type("Torappu.Battle", "GameModeMeta+GameModeType"),
                    configuration.node_type == 262144 ? "ROGUELIKE_DUEL" : "ROGUELIKE"));
            runtime->SetField(mode, "isDeterministic", true);
            runtime->SetField(mode, "allowManualTick", false);
            runtime->SetField(mode, "playerSide", side);
            SetReference(mode, "extraData", roguelike);
        } else {
            // Use the material's own DEFAULT, including its null extraData.
            const auto size = runtime->ValueSize(type);
            runtime->GetStaticField(type, "DEFAULT", runtime->Unbox(mode), size);
            // Batched screening needs the game's deterministic scheduler.
            // The Unity-loop worker lets the engine advance ordinary coroutines.
            runtime->SetField(mode, "isDeterministic", !client_clock);
        }
        const auto optional_mode = runtime->ConstructNullableValue(
            runtime->FieldClass(runtime->GetObjectClass(input), "gameModeMeta"), mode);
        runtime->SetField(input, "gameModeMeta", optional_mode.data(), optional_mode.size());
    }

    void BuildInput() {
        auto* level = Keep(Static(Type("Torappu.Battle", "LevelUtils"), "LoadLevel", {String(configuration.level_id)}));
        if (level == nullptr) {
            throw std::runtime_error("Original LevelUtils.LoadLevel returned null: " + configuration.level_id);
        }
        inspection_original_level = level;
        step = "prepare_scheduled_level";
        level = PrepareScheduledLevel(level);
        if (configuration.entry.initial_cost) {
            step = "configure_initial_cost";
            auto* options = CloneLevelPart(runtime->GetField<Object*>(level, "options"));
            const auto cost = *configuration.entry.initial_cost;
            if (cost > runtime->GetField<std::int32_t>(options, "maxCost")) {
                throw std::runtime_error("Initial deployment cost exceeds the original level maximum");
            }
            runtime->SetField(options, "initialCost", cost);
            SetReference(level, "options", options);
        }
        step = "configure_boxes";
        ConfigureBoxes(level);
        step = "create_operators";
        auto* characters = Keep(runtime->NewArray(Type("Torappu", "AdvancedCharacterInst"),
            configuration.operators.size()));
        for (std::size_t index = 0; index < configuration.operators.size(); ++index) {
            runtime->ArraySetValue(characters, index, CreateOperator(configuration.operators[index],
                static_cast<std::int32_t>(index + 1)));
        }

        step = "convert_battle_player_data";
        auto difficulty = configuration.difficulty;
        auto side = Enum("Torappu", "PlayerSide", "DEFAULT", "Torappu.Common");
        bool is_memory = false;
        bool reset_ids = true;
        bool submit_predefined_slots = false;
        auto* in_out = Instance("Torappu.Battle", "BattleInOut");
        // StartBattle binds the tag before conversion. Keep it in subsequent InParams copies.
        const auto tag = UsesDefaultBattleMode() ? "default" : "roguelike";
        auto* game_tag = Keep(Token(in_out, native::MethodId::PrepareGameTag, {String(tag)}));
        if (!game_tag || runtime->ReadString(runtime->GetField<Object*>(game_tag, "gameTag")) != tag) {
            throw std::runtime_error("Original game tag was not prepared: " + std::string(tag));
        }
        auto* player = Keep(Static(Type("Torappu.Battle", "BattleDataConverter"),
            "ConvertToBattlePlayerData", {characters, level, &difficulty, nullptr,
                &is_memory, &side, &reset_ids, &submit_predefined_slots}));
        if (player == nullptr) {
            throw std::runtime_error("Original BattleDataConverter returned null player data");
        }
        ConfigureRandomTargets(player);

        auto* input = New(Type("Torappu.Battle", "BattleInOut+InParams"), false);
        SetValue(input, "gameTagMeta", game_tag);
        SetText(input, "battleId", "arkrogue-local-" + record_identity + "-" + std::to_string(session_number));
        SetReference(input, "levelData", level);
        auto* players = NewField(input, "playerDataList");
        Call(players, "Add", {player});
        SetReference(input, "playerDataList", players);
        runtime->SetField(input, "difficulty", difficulty);
        runtime->SetField(input, "isPractise", true);
        runtime->SetField(input, "sysMenuStyle",
            Enum("Torappu.Battle.UI", "BattleSysMenuStyle", "NO_REWARD"));
        runtime->SetField(input, "uploadBattleLog", false);

        step = "populate_game_mode";
        PopulateBattleStage(input);
        PopulateGameMode(input, player, side);
        step = "populate_runes";
        PopulateRunes(input, level);
        step = "bind_battle_input";
        BindReplayInput(input, player);

        Call(in_out, "SetInParams", {runtime->Unbox(input)});
        if (!ReadBox<bool>(*runtime, Call(in_out, "get_hasInput"))) {
            throw std::runtime_error("Original BattleInOut did not retain the input");
        }
        prepared_input = input;
    }

    void BeginCoroutineWait(Object* routine, Object*& wait, Object*& wrapped) {
        auto* wait_type = Type("Torappu", "WaitForStartCoroutine", "Torappu.Common");
        const auto* constructor = runtime->FindMethod(wait_type, ".ctor", 2);
        auto* delegate_type = Keep(runtime->ParameterType(constructor, 1));
        // 精确选择 Delegate.CreateDelegate(Type,Object,string)，由原版委托绑定器
        // 按 Func<IEnumerator,Coroutine> 签名匹配 MonoBehaviour.StartCoroutine。
        auto* starter = Keep(Token(nullptr, native::MethodId::CreateDelegate,
            {delegate_type, global_initializer, String("StartCoroutine")}));
        if (starter == nullptr) {
            throw std::runtime_error("Unity coroutine starter delegate could not be bound");
        }
        wait = New(wait_type, false);
        std::array<void*, 2> arguments{routine, starter};
        runtime->Call(wait, constructor, arguments);
        wrapped = Keep(Call(wait, "get_wrappedRoutine"));
        if (wrapped == nullptr) {
            throw std::runtime_error("Original coroutine completion wrapper has no routine");
        }
    }

    // Retain only the ResourceManager's own extra references to named assets.
    // Never carry a live pool, its handler, its preload arrays, or battle objects
    // between scenes. The next session still runs the full Gather and LoadPools.
    struct RetainedAsset {
        std::string path;
        il2cpp::RootHandle handle;
    };
    std::vector<RetainedAsset> screen_assets;
    std::string screen_stage;
    unsigned screen_cleanups = 0;

    void ReleaseScreenAssets() {
        while (!screen_assets.empty()) {
            const auto handle = screen_assets.back().handle;
            auto* asset = runtime->GetRoot(handle);
            if (IsAlive(asset)) Token(nullptr, native::MethodId::UnloadResource, {asset});
            runtime->Unroot(handle);
            screen_assets.pop_back();
        }
        screen_stage.clear();
    }

    void RetainScreenAssets(Object* configs, Object* preloads) {
        if (!fast_screen || configuration.axis) return;
        constexpr std::size_t limit = 512;
        auto* dynamic = Keep(Call(configs, "ToArray"));
        const auto rows = runtime->ArrayLength(dynamic) + runtime->ArrayLength(preloads);
        if (rows > limit) {
            ReleaseScreenAssets();
            return;
        }
        std::set<std::string> paths;
        for (auto* array : {dynamic, preloads}) {
            auto* elem = runtime->ArrayElementClass(runtime->GetObjectClass(array));
            const auto resource = runtime->GetStaticField<std::int32_t>(
                runtime->FieldClass(elem, "sourceType"), "RESOURCE");
            const auto n = runtime->ArrayLength(array);
            for (std::size_t i = 0; i < n; ++i) {
                auto* row = runtime->ArrayGetValue(array, i);
                if (!row || runtime->GetField<std::int32_t>(row, "sourceType") != resource ||
                    runtime->GetField<Object*>(row, "prototype")) continue;
                const auto path = OptionalString(runtime->GetField<Object*>(row, "assetName"));
                if (!path.empty()) paths.insert(path);
            }
        }
        // A changed roster or variant can select new resources on the same map.
        if (paths.size() == screen_assets.size() &&
            std::equal(paths.begin(), paths.end(), screen_assets.begin(),
                [this](const auto& path, const auto& retained) {
                    return path == retained.path && IsAlive(runtime->GetRoot(retained.handle));
                })) return;
        ReleaseScreenAssets();
        screen_assets.reserve(paths.size());
        screen_stage = configuration.stage_id;
        for (const auto& path : paths) {
            auto* asset = Token(nullptr, native::MethodId::LoadResource, {String(path)});
            if (asset) screen_assets.push_back({path, runtime->Root(asset)});
        }
    }

    bool DeferExtraCollection() {
        // The original scene transition has already unloaded unused assets.
        // Bound only our additional host collection; never defer scene teardown.
        if (!fast_screen || configuration.axis || restart_after_cleanup || screen_assets.empty())
            return false;
        bool force = false;
        const auto used = ReadBox<std::int64_t>(*runtime,
            Static(Type("System", "GC", "mscorlib"), "GetTotalMemory", {&force}));
        return used > 0 && used < 640LL * 1024 * 1024 && ++screen_cleanups < 5;
    }

    void BeginResourceGather() {
        step = "initialize_original_buff_templates";
        // 原版禁用模板数据库时，改从 holder 建立运行字典。
        auto* remote = Instance("Torappu.Config", "RemoteConfig", "Torappu.Common");
        if (ReadBox<bool>(*runtime, Call(remote, "get_disableBuffTemplateDB"))) {
            Token(Instance("Torappu.Battle", "BuffDB"), native::MethodId::LoadBuffTemplates);
        }
        step = "gather_original_battle_resources";
        auto* level = runtime->GetField<Object*>(prepared_input, "levelData");
        auto* players = runtime->GetField<Object*>(prepared_input, "playerDataList");
        auto difficulty = runtime->GetField<std::int32_t>(prepared_input, "difficulty");
        auto* routine = Keep(Call(collector, "Gather", {level, players, pool_asset_loader, &difficulty}));
        if (routine == nullptr) {
            throw std::runtime_error("Original ResourceCollector.Gather returned no coroutine");
        }
        BeginCoroutineWait(routine, gather_wait, gather_wrapped_routine);
        gather_started_ms = GetTickCount64();
        gather_running = true;
    }

    bool ResourceGatherFinished() {
        if (!ReadBox<bool>(*runtime, Call(gather_wait, "get_keepWaiting"))) {
            gather_running = false;
            return true;
        }
        if (GetTickCount64() - gather_started_ms >= kResourceGatherTimeoutMs) {
            throw std::runtime_error(
                "Original ResourceCollector.Gather did not complete within 120 seconds; inspect the Unity error log");
        }
        return false;
    }

    void PreloadResourcesAndLoadMap() {
        step = "preload_original_battle_pools";
        auto* runtime_configs = Keep(Call(collector, "GetRuntimeLoadConfigs"));
        if (runtime_configs == nullptr) {
            throw std::runtime_error("Original ResourceCollector returned no runtime load configuration");
        }
        SetReference(prepared_input, "runtimeLoadConfig", runtime_configs);
        auto* in_out = Instance("Torappu.Battle", "BattleInOut");
        Call(in_out, "SetInParams", {runtime->Unbox(prepared_input)});
        auto* preloads = Keep(Call(collector, "GetPreloadConfigs"));
        if (preloads == nullptr) {
            throw std::runtime_error("Original ResourceCollector returned no preload configuration");
        }
        // 精确选择 IList<ObjectConfig>，避免同参数数量的 PreloadConfigAsset 重载。
        Token(nullptr, native::MethodId::LoadPools, {preloads});
        RetainScreenAssets(runtime_configs, preloads);

        step = "load_original_map_scene_async";
        scene_operation = LoadOriginalMapScene(in_out);
        if (scene_operation == nullptr) throw std::runtime_error("Unity did not start the map scene load");
        // 场景内原版 BattleLauncher 读取已绑定输入并建场。
        state = BattleStartupState::LoadingBattleScene;
    }

    Object* LoadOriginalMapScene(Object* in_out) {
        auto* level = runtime->GetField<Object*>(prepared_input, "levelData");
        auto* scene_name = Keep(Static(Type("Torappu.Battle", "LevelUtils"), "GetSceneName", {level}));
        if (scene_name == nullptr) {
            throw std::runtime_error("Original LevelUtils.GetSceneName returned null");
        }
        auto* path = Keep(Static(Type("Torappu.Battle", "ResourceRouter"), "GetMapScenePath", {scene_name}));
        if (path == nullptr) {
            throw std::runtime_error("Original ResourceRouter.GetMapScenePath returned null");
        }
        Call(in_out, "set_sceneAssetPath", {path});
        auto mode = Enum("UnityEngine.SceneManagement", "LoadSceneMode", "Single", "UnityEngine.CoreModule");
        return Keep(Static(Type("Torappu.Resource", "ResourceManager", "Torappu.Common"),
                           "LoadSceneAsync", {path, &mode}));
    }

    // Model two render updates per 30 Hz logic frame. Round up to a whole
    // microsecond. Some baked animation callbacks require elapsed > key time,
    // and fixedDeltaTime/2 falls just short of a nominal 60 Hz interval.
    static constexpr float client_delta = 16667.0f / 1000000.0f;

    // Keep the original presentation callback. Client mode also needs a
    // bounded opening step so Unity cannot spend a long frame on coroutines.
    const bool fast_screen = result_only && GetEnvironmentVariableW(L"ARKROGUE_SCREEN_FAST", nullptr, 0);
    const bool client_clock = fast_screen && GetEnvironmentVariableW(L"ARKROGUE_CLIENT_CLOCK", nullptr, 0);
    bool AlignedClock() const noexcept {
        return result_only && !client_clock && configuration.standard_group && !configuration.axis &&
               !GetEnvironmentVariableW(L"ARKROGUE_REWIND_LAB", nullptr, 0);
    }
    bool presenting = false;
    float saved_capture_delta = 0.0f;

    void ScreenPresentation(bool enabled) {
        if (!fast_screen || configuration.axis || enabled == presenting) return;
        auto* type = Type("UnityEngine", "Time", "UnityEngine.CoreModule");
        if (enabled) {
            saved_capture_delta = ReadBox<float>(*runtime, Static(type, "get_captureDeltaTime"));
        }
        float delta = enabled ? (client_clock ? client_delta : 0.25f) : saved_capture_delta;
        Static(type, "set_captureDeltaTime", {&delta});
        if (ReadBox<float>(*runtime, Static(type, "get_captureDeltaTime")) != delta)
            throw std::runtime_error("Unexpected screen presentation clock");
        // The original scene can reapply a presentation frame cap. Keep
        // the resident screen responsive at both clock transitions.
        SetIdleFrameRate(false);
        presenting = enabled;
    }

    // Only the dedicated fast-screen process may pace Unity's outer loop.
    // Never change fixedDeltaTime, the original game speed level, step limits
    // or the controller pause used for command/effect boundaries.
    bool screen_clock = false;
    DWORD_PTR previous_screen_affinity = 0;

    void SelectScreenCpu() {
        char raw[8]{};
        const DWORD n = GetEnvironmentVariableA("ARKROGUE_SCREEN_CPU", raw, sizeof(raw));
        if (!n) return;
        if (n >= sizeof(raw)) {
            PlayerLog(log, "screen_cpu=unavailable");
            return;
        }
        // Optional logical CPU or inclusive range within the current processor group.
        // Never widen the caller's affinity or partially apply a disallowed range.
        unsigned first{}, last{};
        auto parsed = std::from_chars(raw, raw + n, first);
        last = first;
        if (parsed.ec == std::errc{} && parsed.ptr != raw + n && *parsed.ptr == '-')
            parsed = std::from_chars(parsed.ptr + 1, raw + n, last);
        if (parsed.ec != std::errc{} || parsed.ptr != raw + n || first > last ||
            last >= std::numeric_limits<DWORD_PTR>::digits) {
            PlayerLog(log, "screen_cpu=unavailable");
            return;
        }
        DWORD_PTR mask = 0;
        for (unsigned cpu = first; cpu <= last; ++cpu) mask |= DWORD_PTR{1} << cpu;
        GROUP_AFFINITY allowed{};
        if (GetActiveProcessorGroupCount() != 1 ||
            !GetThreadGroupAffinity(GetCurrentThread(), &allowed) ||
            (allowed.Mask & mask) != mask) {
            PlayerLog(log, "screen_cpu=unavailable");
            return;
        }
        previous_screen_affinity = SetThreadAffinityMask(GetCurrentThread(), mask);
        if (previous_screen_affinity)
            PlayerLog(log, "screen_cpu=" + std::string(raw, n));
        else
            PlayerLog(log, "screen_cpu=unavailable");
    }

    void RestoreScreenCpu() {
        if (!previous_screen_affinity) return;
        if (!SetThreadAffinityMask(GetCurrentThread(), previous_screen_affinity))
            throw std::runtime_error("Cannot restore the previous screen thread affinity");
        previous_screen_affinity = 0;
        PlayerLog(log, "screen_cpu=restored");
    }

    // Keep the engine's own synchronous animation path for event-only
    // screens. A separate worker explicitly opts in. Full battles, scouts,
    // rewind runs and unknown stages retain their original scheduler.
    bool pose_hook = false;
    bool event_poses = false;
    std::optional<bool> saved_pose_scheduler;

    bool PoseScheduler() {
        return ReadBox<bool>(*runtime, Token(nullptr, native::MethodId::ReadPoseBatch));
    }

    void SetPoseScheduler(bool value) {
        Token(nullptr, native::MethodId::WritePoseBatch, {&value});
        if (PoseScheduler() != value) throw std::runtime_error("Screen pose scheduler mismatch");
    }

    void ValidatePoseMetadata() {
        auto* fp = Type("Torappu", "FP", "Torappu.Common");
        auto* animator = Type("Torappu.Battle", "SpineAnimator");
        auto* baker = Type("Torappu.Battle", "BakeMuzzleController");
        auto* follower = Type("Spine.Unity", "BoneFollower", "spine-unity");
        auto* followers = runtime->FieldClass(animator, "m_boneFollowers");
        if (runtime->ValueSize(fp) != sizeof(std::int64_t) ||
            runtime->ArrayElementClass(followers) != follower ||
            runtime->FieldClass(animator, "bakeMuzzleController") != baker ||
            Enum("Spine.Unity", "UpdateMode", "EverythingExceptMesh", "spine-unity") != screen_pose::except_mesh ||
            Enum("Spine.Unity", "UpdateMode", "FullUpdate", "spine-unity") != screen_pose::full ||
            Enum("Spine.Unity", "UpdateMode", "OnlyEventTimelines", "spine-unity") != screen_pose::events)
            throw std::runtime_error("Unexpected screen pose metadata");
    }

    void EnterEventPoses() {
        // The aligned loop owns deferred pose dispatch, including full-pose
        // fallbacks. Suspend the batcher for the same lifetime as the clock.
        const bool aligned = AlignedClock();
        if (!aligned && !screen_pose::Eligible(
                configuration.stage_id, fast_screen, screen_clock, configuration.axis.has_value(),
                events.Scouting(), GetEnvironmentVariableW(L"ARKROGUE_REWIND_LAB", nullptr, 0) != 0,
                pose_hook && ScreenEventPosesRequested())) return;
        if (saved_pose_scheduler.has_value()) throw std::runtime_error("Overlapping pose screens");
        ValidatePoseMetadata();
        saved_pose_scheduler = PoseScheduler();
        if (*saved_pose_scheduler) {
            try { SetPoseScheduler(false); }
            catch (...) {
                SetPoseScheduler(true);
                saved_pose_scheduler.reset();
                throw;
            }
        }
        event_poses = !aligned;
    }

    void LeaveEventPoses() {
        if (!saved_pose_scheduler.has_value()) return;
        if (PoseScheduler() != *saved_pose_scheduler) SetPoseScheduler(*saved_pose_scheduler);
        saved_pose_scheduler.reset();
        if (!event_poses) return;
        event_poses = false;
        PlayerLog(log, "screen_pose_scheduler_restored session=" + std::to_string(session_number));
    }

    void SetScreenClock(bool enabled) {
        if (!enabled) LeaveEventPoses();
        if (!enabled) RestoreScreenCpu();
        if (enabled == screen_clock) return;
        if (enabled && (!fast_screen || configuration.axis || events.Scouting() ||
                        GetEnvironmentVariableW(L"ARKROGUE_REWIND_LAB", nullptr, 0))) return;
        auto* type = Type("UnityEngine", "Time", "UnityEngine.CoreModule");
        if (client_clock) {
            float delta = enabled ? client_delta : saved_capture_delta;
            Static(type, "set_captureDeltaTime", {&delta});
            if (ReadBox<float>(*runtime, Static(type, "get_captureDeltaTime")) != delta)
                throw std::runtime_error("Unity clock did not adopt the requested interval");
            screen_clock = enabled;
            if (enabled) SelectScreenCpu();
            PlayerLog(log, enabled ? "client_clock_us=16667" : "client_clock=restored");
            return;
        }
        const auto read_scale = [&] {
            return ReadBox<float>(*runtime, Static(type, "get_timeScale"));
        };
        // Do not override a stage that already selected its own clock.
        if (enabled && read_scale() != 1.0f) return;
        float scale = enabled ? 8.0f : 1.0f;
        Static(type, "set_timeScale", {&scale});
        if (read_scale() != scale) throw std::runtime_error("Unexpected screen battle clock");
        screen_clock = enabled;
        if (enabled) {
            SelectScreenCpu();
            EnterEventPoses();
        }
        PlayerLog(log, enabled ? "screen_outer_clock=8" : "screen_outer_clock=restored");
    }

    bool mode_table_loaded = false;

    ULONGLONG park_after_ms = 0;
    bool parked_for_control = false;

    void SetIdleFrameRate(bool idle, bool parked = false) {
        // A Python search can leave a resident process waiting between rounds.
        // Stay responsive between adjacent cases, then reduce empty-scene work.
        parked_for_control = parked;
        park_after_ms = idle && !parked && fast_screen && !configuration.axis && session_number
            ? GetTickCount64() + 1000 : 0;
        try {
            // The control pipe is serviced by Unity. A short gap between
            // headless cases should not add 100 ms per handshake.
            const bool experiment = result_only && !configuration.axis;
            int rate = idle ? (experiment && !parked ? 120 : 10) : -1;
            Static(Type("UnityEngine", "Application", "UnityEngine.CoreModule"),
                   "set_targetFrameRate", {&rate});
        } catch (...) {
            // Optional power-saving hint; never fail battle lifecycle on failure.
        }
    }

    void StartSession() {
        if (!screen_assets.empty() && screen_stage != configuration.stage_id) ReleaseScreenAssets();
        standard_receipt.clear();
        events.ConfigureScout(result_only && !configuration.axis);
        standard_skipped_stories = 0;
        if (client_clock && (!configuration.standard_group || configuration.axis))
            throw std::runtime_error("Client clock requires a standard screening session");
        if (IsCrisisStage() && (!result_only || configuration.standard_group || configuration.axis))
            throw std::runtime_error("Crisis stages require the isolated experiment runner");
        if (configuration.standard_group && !result_only)
            throw std::runtime_error("Standard stages require the isolated experiment runner");
        manual_axis.reset();
        if (configuration.axis) {
            axis_receipt_session = session_number;
            AxisReceipt("started", "session_started");
            if (configuration.axis->executor == AxisExecutor::NativeManual) {
                for (const auto& action : configuration.axis->actions) {
                    if (action.phase == AxisPhase::PausedUi) manual_paused_actions.push_back(action);
                }
                manual_axis.emplace(session_number, manual_paused_actions, kManualAxisCapabilities);
            }
        }
        SetIdleFrameRate(false);
        if (!operation_record_prepared) PrepareOperationRecord();
        operation_record_prepared = false;
        if (!mode_table_loaded) {
            auto* table = Instance("Torappu", "RoguelikeTopicDB");
            if (!ReadBox<bool>(*runtime, Static(Type("Torappu.DB", "DBLoader"), "LoadTable", {table}))) {
                throw std::runtime_error("Original RoguelikeTopicDB load failed");
            }
            mode_table_loaded = true;
        }
        presentation_complete = false;
        failure_confirmation_ready = false;
        random_targets_confirmed = false;
        battle_input_ready = false;
        opening_confirmed = false;
        input_step = 0;
        session_started_ms = GetTickCount64();
        session_started_utc = UtcNow();
        if (result_only) {
            events.Begin(log, *runtime, records_directory, record_identity, session_number, configuration.snapshot_sha256);
        }
        ExecuteLua("__ark_player_battle_lifecycle.session = " + std::to_string(session_number) +
                   "; __ark_player_battle_lifecycle.complete = -1; __ark_player_battle_lifecycle.seed = " +
                   std::to_string(SessionBattleSeed()));
        state = BattleStartupState::PreparingInput;
        step = "prepare_new_battle_session";
    }

    void StartNextSession() {
        ++session_number;
        StartSession();
    }

    static std::string UtcNow() {
        SYSTEMTIME time{};
        GetSystemTime(&time);
        char text[32]{};
        const auto count = sprintf_s(text, "%04u-%02u-%02uT%02u:%02u:%02u.%03uZ",
            static_cast<unsigned>(time.wYear), static_cast<unsigned>(time.wMonth), static_cast<unsigned>(time.wDay),
            static_cast<unsigned>(time.wHour), static_cast<unsigned>(time.wMinute), static_cast<unsigned>(time.wSecond),
            static_cast<unsigned>(time.wMilliseconds));
        if (count <= 0) throw std::runtime_error("Cannot format session UTC time");
        return text;
    }

    void ArchiveSession(bool natural) {
        SetScreenClock(false);
        if (last_recorded_session == session_number) return;
        std::string_view outcome = "user_ended";
        if (natural) {
            const auto result = ReadBox<std::int32_t>(*runtime, Token(controller, native::MethodId::GetBattleResult));
            if (result == Enum("Torappu.Battle", "BattleController+GameResult", "WIN")) outcome = "win";
            else if (result == Enum("Torappu.Battle", "BattleController+GameResult", "LOSE")) outcome = "lose";
            else throw std::runtime_error("Finished battle has no original win/loss result to archive");
        }
        managed_frame.Release(*runtime);
        const auto scout_receipt = events.ScoutReceipt(outcome);
        if (events.Scouting()) outcome = "user_ended";
        if (events.Open()) {
            events.Sample(*runtime, controller);
            events.End(outcome);
        }
        const std::string record = "{\n\"schema\":\"arkrogue-session-result-v1\",\n\"session\":" +
            std::to_string(session_number) + ",\n\"pid\":" + std::to_string(GetCurrentProcessId()) +
            ",\n\"started_utc\":" + QuoteJson(session_started_utc) + ",\n\"ended_utc\":" + QuoteJson(UtcNow()) +
            ",\n\"session_elapsed_ms\":" + std::to_string(GetTickCount64() - session_started_ms) +
            ",\n\"outcome\":" + QuoteJson(outcome) + ",\n\"presentation_complete\":" +
            (presentation_complete ? "true" : "false") + ",\n\"snapshot_sha256\":" + QuoteJson(configuration.snapshot_sha256) +
            standard_receipt + scout_receipt + ",\n\"input\":" + configuration.source_json + "\n}\n";
        std::filesystem::create_directories(records_directory);
        const auto path = records_directory / ("player-" + record_identity + "-" + std::to_string(session_number) + ".json");
        auto recorded_path = Utf8(path);
        auto temporary = path;
        temporary += L".tmp";
        try {
            std::ofstream output(temporary, std::ios::binary | std::ios::trunc);
            if (!output || !output.write(record.data(), static_cast<std::streamsize>(record.size()))) {
                throw std::runtime_error("Cannot write battle session result");
            }
            output.close();
            if (!output) throw std::runtime_error("Cannot finish writing battle session result");
            if (std::filesystem::exists(path)) throw std::runtime_error("Battle session result already exists");
            std::filesystem::rename(temporary, path);
        } catch (...) {
            std::error_code ignored;
            std::filesystem::remove(temporary, ignored);
            throw;
        }
        last_record_path = std::move(recorded_path);
        last_recorded_outcome = outcome;
        last_recorded_session = session_number;
        if (natural) AxisReceipt("finished", outcome, nullptr, {}, {}, {}, ObservedManualAxisSeed());
        else InterruptAxis("user_ended");
    }

    void PollPresentationComplete() {
        if (presentation_complete) return;
        // 查询源码和名字只持有一次；返回数组仅在本次同步读取期间持根。
        auto* values = Token(lua_environment, native::MethodId::ExecuteLuaString,
                             {presentation_query, lua_chunk_name, nullptr});
        if (values == nullptr) {
            throw std::runtime_error("Original Lua presentation query returned no result array");
        }
        const auto handle = runtime->Root(values);
        try {
            auto* value = runtime->ArrayGetValue(values, 0);
            presentation_complete = ReadBox<bool>(*runtime, value);
        } catch (...) {
            runtime->Unroot(handle);
            throw;
        }
        runtime->Unroot(handle);
        if (presentation_complete) step = "original_battle_presentation_complete";
    }

    struct FailurePanel {
        Object* panel = nullptr;
        native::MethodId click = native::MethodId::ConfirmBattleFailure;
    };

    FailurePanel ConfirmableFailurePanel() const {
        if (state != BattleStartupState::Finished || presentation_complete) return {};
        constexpr auto ui_namespace = "Torappu.Battle.UI";
        auto* ui = runtime->GetStaticField<Object*>(Type(ui_namespace, "UIController"), "s_instance");
        if (!IsAlive(ui)) return {};
        const auto failed = Enum(ui_namespace, "UIStateEnum", "BATTLE_FAILED");
        if (ReadBox<std::int32_t>(*runtime, Call(ui, "get_currentState")) != failed) return {};
        auto* machine = Call(ui, "get_stateMachine");
        auto* node = machine ? Call(machine, "get_currentState") : nullptr;
        if (!runtime->IsInstance(node, Type(ui_namespace, "UIBattleFailedState"))) return {};
        const auto active = [&](Object* panel) {
            return IsAlive(panel) && ReadBox<bool>(*runtime, Call(panel, "get_isActiveAndEnabled"));
        };
        const auto* plugin_type = FailurePluginTypeName(configuration.topic_id);
        auto* plugin = plugin_type ? Call(ui, "get_plugin") : nullptr;
        if (IsAlive(plugin) && runtime->IsInstance(plugin, Type(ui_namespace, plugin_type))) {
            auto* mask = runtime->GetField<Object*>(plugin, "m_failedPanel");
            if (active(mask)) {
                auto* canvas = runtime->GetField<Object*>(mask, "m_canvasGroup");
                if (IsAlive(canvas) && ReadBox<bool>(*runtime, Call(canvas, "get_blocksRaycasts")) &&
                        ReadBox<bool>(*runtime, Call(canvas, "get_interactable"))) {
                    return {mask, native::MethodId::ConfirmRoguelikeFailure};  // UIRoguelikeBattleFailedMask.OnPanelClick
                }
                return {};
            }
        }
        auto* panel = runtime->GetField<Object*>(node, "_failedPanel");
        if (!active(panel) || !IsAlive(runtime->GetField<Object*>(panel, "_raycastBtn"))) return {};
        // 原版使用同一个按钮可交互状态决定是否接收点击，包括多页切换期间。
        if (ReadBox<bool>(*runtime, Call(panel, "get_isRaycastBlock"))) return {};
        return {panel, native::MethodId::ConfirmBattleFailure};  // UIBattleFailedPanel.OnPanelClicked
    }

    bool RequestCleanup(bool restart) {
        // Reusing a Player is supported; reusing the same axis attempt ID is not.
        if (restart && configuration.axis) return false;
        if (!environment_ready || controller == nullptr) return false;
        if (state == BattleStartupState::Finished) {
            if (!result_only || restart || configuration.axis) {
                if (!presentation_complete) return false;
                if (record_decision == "pending" || record_decision == "playing") return false;
            }
        } else if (restart || (state != BattleStartupState::Ready &&
                               state != BattleStartupState::Running)) {
            return false;
        }
        // End can also arrive in Ready, before the original opening callback.
        if (presenting) ScreenPresentation(false);
        ArchiveSession(state == BattleStartupState::Finished);
        restart_after_cleanup = restart;
        cleanup_requested_at = update_number;
        cleanup_started_ms = GetTickCount64();
        cleanup_step = 0;
        state = BattleStartupState::Cleaning;
        step = "battle_cleanup_requested";
        return true;
    }

    bool CleanupCoroutineFinished() {
        if (ReadBox<bool>(*runtime, Call(cleanup_wait, "get_keepWaiting"))) return false;
        cleanup_running = false;
        cleanup_wait = nullptr;
        cleanup_wrapped_routine = nullptr;
        return true;
    }

    void BeginEmptySceneCleanup() {
        step = "detach_original_battle_pool_preload";
        if (IsAlive(pool_root)) {
            auto* pool = Component(pool_root, "Torappu.ObjectPool.PoolManager, Assembly-CSharp");
            auto* flow_type = Type("Torappu", "GameFlowController");
            const auto* remove = runtime->FindMethod(flow_type, "remove_onSceneLoaded", 1, true);
            auto* delegate_type = Keep(runtime->ParameterType(remove, 0));
            auto* callback = Keep(Token(nullptr, native::MethodId::CreateDelegate, {delegate_type, pool, String("_OnSceneLoaded")}));
            if (callback == nullptr) {
                throw std::runtime_error("Original battle pool preload callback could not be bound");
            }
            // 空场景没有 BattleController。保留原版卸载回调，只移除本场对象池的预建回调。
            std::array<void*, 1> arguments{callback};
            runtime->Call(nullptr, remove, arguments);
        }
        step = "unload_original_battle_scene";
        auto* options_type = Type("Torappu", "GameFlowController+Options");
        const auto size = runtime->ValueSize(options_type);
        std::vector<std::byte> options(size);
        runtime->GetStaticField(options_type, "DEFAULT", options.data(), options.size());
        auto* routine = Keep(Token(game_flow, native::MethodId::LoadEmptyScene, {options.data()}));
        if (routine == nullptr) {
            throw std::runtime_error("Original empty-scene cleanup returned no coroutine");
        }
        BeginCoroutineWait(routine, cleanup_wait, cleanup_wrapped_routine);
        cleanup_running = true;
        cleanup_step = 2;
    }

    void FinishCleaning() {
        root_lifetime = RootLifetime::Session;
        if (restart_after_cleanup) {
            StartNextSession();
        } else {
            SetIdleFrameRate(true);
            state = BattleStartupState::EnvironmentReady;
            step = "environment_ready_without_battle";
        }
    }

    void TickCleaning() {
        if (update_number <= cleanup_requested_at) return;
        if (GetTickCount64() - cleanup_started_ms >= kResourceGatherTimeoutMs) {
            throw std::runtime_error("Original battle cleanup did not complete within 120 seconds");
        }
        switch (cleanup_step) {
        case 0: {
            step = "reset_original_battle_runtime";
            // 原转场外层先恢复 Unity 时钟；此处直接调用其空场景清理内层。
            float scale = 1.0f;
            Static(Type("UnityEngine", "Time", "UnityEngine.CoreModule"), "set_timeScale", {&scale});
            bool paused = true;
            auto pause_key = Enum("Torappu.Battle", "Consts+BattlePauseKey", "UI_CONTROLLER");
            Call(controller, "SetPaused", {&paused, &pause_key});
            Call(controller, "ClearRunTimeData");
            // 保留模式到原场景 OnDestroy；仍存活的决斗卡牌会读取它。
            if (ReadBox<bool>(*runtime, Static(Type("Torappu", "GameFlowController"),
                                              "get_hasAdditiveScene"))) {
                bool by_scene_transition = true;
                auto* routine = Keep(Token(game_flow, native::MethodId::RemoveAdditiveScene, {&by_scene_transition}));
                if (routine == nullptr) {
                    throw std::runtime_error("Original additive cleanup returned no coroutine");
                }
                BeginCoroutineWait(routine, cleanup_wait, cleanup_wrapped_routine);
                cleanup_running = true;
                cleanup_step = 1;
            } else {
                BeginEmptySceneCleanup();
            }
            break;
        }
        case 1:
            if (CleanupCoroutineFinished()) BeginEmptySceneCleanup();
            break;
        case 2: {
            if (!CleanupCoroutineFinished()) break;
            auto* scene = Keep(Static(Type("UnityEngine.SceneManagement", "SceneManager",
                                          "UnityEngine.CoreModule"), "GetActiveScene"));
            auto* scene_name = Keep(Call(scene, "get_name"));
            if (scene_name == nullptr || runtime->ReadString(scene_name) != "empty_scene") {
                throw std::runtime_error("Original scene cleanup did not enter empty_scene");
            }
            if (IsAlive(controller) || IsAlive(runtime->GetStaticField<Object*>(
                    Type("Torappu.Battle.UI", "UIController"), "s_instance"))) {
                throw std::runtime_error("Original battle objects survived empty-scene cleanup");
            }
            Token(collector, native::MethodId::ResetResourceCollector);
            // 原 Pool 可能只保留了这一次；结束该活根，下一场从原配置模板重建。
            if (IsAlive(pool_root)) {
                Static(Type("UnityEngine", "Object", "UnityEngine.CoreModule"),
                       "Destroy", {pool_root});
            }
            step = "wait_original_battle_services_destroyed";
            cleanup_step = 3;
            break;
        }
        case 3: {
            if (IsAlive(pool_root)) break;
            auto* in_out = Instance("Torappu.Battle", "BattleInOut");
            Token(in_out, native::MethodId::ClearBattleInOut);
            SetReference(collector, "_audioLoader", nullptr);
            controller = nullptr;
            prepared_input = nullptr;
            inspection_original_level = nullptr;
            pool_root = nullptr;
            pool_asset_loader = nullptr;
            gather_wait = nullptr;
            gather_wrapped_routine = nullptr;
            scene_operation = nullptr;
            sweep_in_flight = nullptr;
            ReleaseRoots(session_roots);
            ReleaseRoots(cleanup_roots);
            // 活根的 OnDestroy 及宿主根释放后，再等待实际未使用资源回收。
            if (DeferExtraCollection()) {
                FinishCleaning();
                break;
            }
            screen_cleanups = 0;
            cleanup_operation = Keep(Static(Type("Torappu.Resource", "ResourceManager",
                "Torappu.Common"), "UnloadUnusedAssets"));
            if (cleanup_operation == nullptr) {
                throw std::runtime_error("Original resource cleanup returned no async operation");
            }
            step = "wait_unused_battle_resources";
            cleanup_step = 4;
            break;
        }
        case 4:
            if (!ReadBox<bool>(*runtime, Call(cleanup_operation, "get_isDone"))) break;
            Static(Type("Torappu.Lua", "LuaManager"), "FullGC");
            Static(Type("System", "GC", "mscorlib"), "Collect");
            cleanup_operation = nullptr;
            ReleaseRoots(cleanup_roots);
            FinishCleaning();
            break;
        default:
            throw std::runtime_error("Invalid battle cleanup phase");
        }
    }

    void TickInput() {
        switch (input_step) {
        case 0:
            step = "construct_configured_original_battle_input";
            BuildInput();
            ++input_step;
            break;
        case 1:
            PrepareBattleServices();
            ++input_step;
            break;
        case 2:
            BeginResourceGather();
            ++input_step;
            break;
        case 3:
            if (!gather_running || ResourceGatherFinished()) {
                PreloadResourcesAndLoadMap();
                ++input_step;
            }
            break;
        default:
            throw std::runtime_error("Invalid battle input preparation phase");
        }
    }

    void TickServices() {
        switch (service_step) {
        case 0:
            step = "initialize_resource_paths_and_original_index";
            InitializeResourcePaths();
            ++service_step;
            break;
        case 1:
            step = "initialize_global_interfaces";
            InitializeGlobalInterfaces();
            ++service_step;
            break;
        case 2:
            LoadServiceTables();
            ++service_step;
            break;
        case 3:
            InitializeVideo();
            step = "initialize_text_input_and_lua";
            InitializePresentationAndLua();
            InitializeAudio();
            EnsurePersistentPresentationServices();
            if (prepared_resources.scene_pairs_output) {
                ExportScenePairs(*prepared_resources.scene_pairs_output);
            }
            environment_ready = true;
            root_lifetime = RootLifetime::Session;
            if (session_number != 0) {
                StartSession();
            } else {
                SetIdleFrameRate(true);
                state = BattleStartupState::EnvironmentReady;
                step = "public_environment_ready";
            }
            break;
        default:
            throw std::runtime_error("Invalid battle preparation phase");
        }
    }

    void PollBattle() {
        if (scene_operation) {
            if (!ReadBox<bool>(*runtime, Call(scene_operation, "get_isDone"))) return;
            scene_operation = nullptr;
        }
        auto* type = Type("Torappu.Battle", "BattleController");
        auto* current = runtime->GetStaticField<Object*>(type, "s_instance");
        if (current == nullptr) {
            return;
        }
        if (current != controller) {
            controller = Keep(current);
            state = BattleStartupState::CreatingBattle;
            step = "original_battle_initializing";
        }
        const auto battle_state = runtime->GetField<std::int32_t>(controller, "m_state");
        if (presenting && battle_state != 1) {
            ScreenPresentation(false);
            if (battle_state == 2) SetScreenClock(true);
        }
        if (!battle_input_ready && (battle_state == 1 || battle_state == 2)) {
            auto* ui = runtime->GetStaticField<Object*>(Type("Torappu.Battle.UI", "UIController"), "s_instance");
            if (ui != nullptr) {
                auto* topbar = Call(ui, "get_topbar");
                auto* pause_mask = Call(topbar, "get_pauseMask");
                if (IsAlive(pause_mask)) {
                    // 保留遮罩显示，让原版卡片拖动状态处理暂停中的部署。
                    bool receives_pointer = false;
                    Call(pause_mask, "set_raycastTarget", {&receives_pointer});
                }
                battle_input_ready = true;
            }
        }
        if (battle_state == 1 && runtime->GetStaticField<Object*>(
                Type("Torappu.Battle.UI", "UIController"), "s_instance") != nullptr) {
            ConfirmRandomTargets();
            ConfirmOpening();
            // 原版战斗开场演出的完成回调负责 StartGame，不在宿主中提前开战。
            state = BattleStartupState::Ready;
            step = "original_battle_ready";
            ScreenPresentation(true);
        } else if (battle_state == 2) {  // 本版本 State.PLAYING。
            ConfirmRandomTargets();
            ConfirmOpening();
            if (configuration.standard_group && standard_receipt.empty()) ConfirmStandardStage();
            state = BattleStartupState::Running;
            step = "original_battle_playing";
            if (events.Open() && !events.Sampled()) events.Sample(*runtime, controller);
        } else if (battle_state == 3) {  // 本版本 State.FINISHED。
            state = BattleStartupState::Finished;
            if (result_only && !configuration.axis) {
                step = "headless_battle_finished";
                ArchiveSession(true);
                return;
            }
            step = presentation_complete ? "original_battle_presentation_complete"
                                         : "original_battle_finished_local";
            PollPresentationComplete();
            if (configuration.axis && configuration.axis->executor == AxisExecutor::NativeAuto) {
                FinishAxisAuto();
            }
            failure_confirmation_ready = ConfirmableFailurePanel().panel != nullptr;
            if (failure_confirmation_ready) step = "await_failure_confirmation";
            PollRecordDecision();
        }
    }
};

BattleStartup::BattleStartup(void* log) : impl_(std::make_unique<Impl>()) { impl_->log = log; }

// Shutdown 在 domain 关闭前配对释放根；析构不触碰可能已经关闭的 IL2CPP。
BattleStartup::~BattleStartup() = default;

void BattleStartup::Begin(il2cpp::Runtime& runtime, std::string_view data_directory,
                          const std::filesystem::path& configuration_path,
                          const std::filesystem::path& records_directory) {
    if (impl_->state != BattleStartupState::Idle) {
        throw std::runtime_error("BattleStartup.Begin is only valid in Idle state");
    }
    impl_->runtime = &runtime;
    impl_->session_number = configuration_path.empty() ? 0 : 1;
    impl_->step = "begin_on_unity_thread";
    try {
        runtime.AttachCurrentUnityThread();
        if (!configuration_path.empty()) impl_->configuration = ReadBattleConfiguration(runtime, configuration_path);
        std::u8string path_bytes(data_directory.size(), u8'\0');
        std::memcpy(path_bytes.data(), data_directory.data(), data_directory.size());
        impl_->data_directory = std::filesystem::absolute(std::filesystem::path(path_bytes));
        impl_->records_directory = std::filesystem::absolute(records_directory);
        impl_->record_identity = std::to_string(GetCurrentProcessId()) + "-" + std::to_string(GetTickCount64());
        if (!std::filesystem::is_directory(impl_->data_directory)) {
            throw std::runtime_error("Prepared ArkRoguePlayer_Data directory does not exist");
        }
        impl_->prepared_resources = ReadPreparedResources(runtime,
            impl_->data_directory.parent_path() / L"prepared-resources.json", impl_->data_directory, impl_->log);
        if (!configuration_path.empty() && (impl_->configuration.material_version != impl_->prepared_resources.material_version ||
            impl_->configuration.source_manifest_sha256 != impl_->prepared_resources.source_manifest_sha256 ||
            impl_->configuration.catalog_sha256 != impl_->prepared_resources.catalog_sha256 ||
            !impl_->prepared_resources.initial_snapshots.contains(impl_->configuration.snapshot_sha256))) {
            throw std::runtime_error("Initial snapshot does not match the prepared Player resource inventory");
        }
        impl_->state = BattleStartupState::PreparingServices;
    } catch (const std::exception& exception) {
        impl_->error = exception.what();
        impl_->state = BattleStartupState::Failed;
    }
}

Object* BattleStartup::InspectionFont() const {
    return impl_->inspection_font;
}

bool BattleStartup::PopulateOpeningWind(il2cpp::Object* system) {
    try {
        if (!impl_->runtime || !impl_->environment_ready || impl_->session_number == 0) return false;
        return impl_->PopulateOpeningWind(system);
    } catch (const std::exception& exception) {
        impl_->error = "prepare_original_storm: " + std::string(exception.what());
        impl_->state = BattleStartupState::Failed;
        return false;
    }
}

Object* BattleStartup::InspectionInput() const {
    return impl_->prepared_input;
}

Object* BattleStartup::InspectionOriginalLevel() const {
    return impl_->inspection_original_level;
}

std::optional<std::int32_t> BattleStartup::ObservedInputSeed() {
    return impl_->ObservedInputSeed();
}

void BattleStartup::BeforeScoutFrame(Object* controller) noexcept {
    auto& events = impl_->events;
    if (events.Scouting() && events.Open() && controller == impl_->controller &&
        impl_->state == BattleStartupState::Running)
        events.BeforeScoutFrame(*impl_->runtime, controller);
}

void BattleStartup::ObserveScoutSpawn(Object* enemy) noexcept {
    if (impl_->events.Scouting() && impl_->events.Open() && impl_->controller)
        impl_->events.ScoutSpawn(*impl_->runtime, impl_->controller, enemy);
}

void BattleStartup::ObserveScoutExit(Object* controller, Object* enemy, bool before) noexcept {
    if (impl_->events.Scouting() && impl_->events.Open() && controller == impl_->controller)
        impl_->events.ScoutExit(*impl_->runtime, controller, enemy, before);
}

Object* BattleStartup::ScreenSweep(Object* (*start)(const il2cpp::Method*), const il2cpp::Method* method) {
    auto& b = *impl_;
    if (!b.fast_screen || b.configuration.axis || b.restart_after_cleanup ||
        b.state != BattleStartupState::Cleaning ||
        b.cleanup_step < 2 || b.cleanup_step > 3 || !b.pool_root)
        return start(method);
    // Multiple original teardown callbacks can enqueue a global sweep
    // while one is still pending. Only share an actual unfinished operation
    // within this cleanup. Never suppress the post-release collection.
    if (b.sweep_in_flight) {
        try {
            if (!ReadBox<bool>(*b.runtime, b.Call(b.sweep_in_flight, "get_isDone")))
                return b.sweep_in_flight;
        } catch (const std::exception&) {
            // An unavailable status is never evidence that a sweep is pending.
        }
        b.sweep_in_flight = nullptr;
    }
    auto* operation = start(method);
    try {
        // These callbacks can run between TickCleaning calls. Either set
        // of live roots is released at step 3, just after clearing this field.
        b.sweep_in_flight = b.Keep(operation);
    } catch (const std::exception&) {
        // The caller still owns the operation. Do not issue it twice.
    }
    return operation;
}

std::optional<std::uint32_t> BattleStartup::FirstExperimentExit() const noexcept {
    return impl_->events.FirstExit();
}

bool BattleStartup::ExperimentUnitLeft(std::string_view id) const noexcept {
    return impl_->events.LeftThisFrame(id);
}

void BattleStartup::ObserveExperimentFrame(Object* controller) noexcept {
    if (impl_->events.Open() && controller == impl_->controller &&
        (impl_->state == BattleStartupState::Running || impl_->state == BattleStartupState::Ready)) {
        impl_->events.Sample(*impl_->runtime, controller);
    }
}

void BattleStartup::ObserveExperimentEnemy(Object* enemy, std::string_view event) noexcept {
    if (impl_->events.Open()) impl_->events.Enemy(*impl_->runtime, enemy, event);
}

std::optional<std::int64_t> BattleStartup::ExperimentHpBefore(Object* entity) noexcept {
    if (!impl_->events.Open() || (impl_->state != BattleStartupState::Running &&
                                 impl_->state != BattleStartupState::Ready)) return {};
    return impl_->events.HpBefore(*impl_->runtime, entity);
}

void BattleStartup::ObserveExperimentHp(Object* entity, std::int64_t before, std::int64_t requested) noexcept {
    if (impl_->events.Open()) impl_->events.HpSet(*impl_->runtime, entity, before, requested);
}

void BattleStartup::ObserveExperimentWave(int wave) noexcept {
    if (impl_->events.Open()) impl_->events.Wave(*impl_->runtime, wave);
}

std::string BattleStartup::ExperimentRewind(std::string_view operation) {
    if (!impl_->result_only || !impl_->events.Open() || !impl_->controller ||
        impl_->state != BattleStartupState::Running)
        throw std::runtime_error("Managed frame requires an active experiment");
    auto& rt = *impl_->runtime;
    auto& image = impl_->managed_frame;
    if (operation == "lab_save") {
        auto stats = image.Capture(rt,impl_->controller);
        impl_->events.SavePoint();
        return stats;
    }
    if (operation == "lab_restore") {
        auto stats = image.Restore(rt,impl_->controller);
        impl_->events.Rollback(BattleInspection::FrameNumber(rt));
        return stats;
    }
    image.Release(rt);
    return {};
}

bool BattleStartup::ClientClock() const noexcept {
    return impl_->client_clock;
}

bool BattleStartup::ScreenEventPosesRequested() noexcept {
    wchar_t value[8]{};
    const auto n = GetEnvironmentVariableW(L"ARKROGUE_SCREEN_POSE", value, 8);
    const auto flag = [](const wchar_t* key) noexcept {
        wchar_t v[2]{};
        return GetEnvironmentVariableW(key, v, 2) == 1 && v[0] == L'1';
    };
    return n == 5 && std::wstring_view(value, 5) == L"bound" &&
           flag(L"ARKROGUE_HEADLESS") && flag(L"ARKROGUE_QUIET") &&
           flag(L"ARKROGUE_EXPERIMENT") && flag(L"ARKROGUE_SCREEN_FAST") &&
           !GetEnvironmentVariableW(L"ARKROGUE_SCOUT_AT", nullptr, 0) &&
           !GetEnvironmentVariableW(L"ARKROGUE_REWIND_LAB", nullptr, 0);
}

void BattleStartup::MarkScreenPoseHook() noexcept {
    impl_->pose_hook = true;
}

bool BattleStartup::ScreenEventPosesActive() const noexcept {
    return impl_->event_poses;
}

Object* BattleStartup::ObservedController() const noexcept {
    if (impl_->state == BattleStartupState::Ready || impl_->state == BattleStartupState::Running ||
            impl_->state == BattleStartupState::Finished) return impl_->controller;
    return nullptr;
}

Object* BattleStartup::CreateInspectionUi(std::string_view source) {
    return impl_->ExecuteLua(source);
}

bool BattleStartup::ObserveAxisTick(Object* controller, bool before_tick) noexcept {
    if (!impl_->configuration.axis || !impl_->axis_receipt_session ||
            impl_->axis_receipt_session != impl_->session_number) return true;
    if (impl_->state == BattleStartupState::Cleaning ||
            impl_->state == BattleStartupState::EnvironmentReady ||
            impl_->state == BattleStartupState::Finished) return true;
    if (impl_->state == BattleStartupState::Failed || impl_->axis_receipt_terminal) {
        // A failed axis must never turn into untracked free play, even if the
        // first callback occurred before PollBattle stored the controller.
        return false;
    }
    try {
        if (impl_->configuration.axis->executor == AxisExecutor::NativeAuto) {
            return impl_->PollAxisAuto(controller, before_tick);
        }
        return impl_->PollManualAxis(controller, before_tick);
    } catch (const std::exception& exception) {
        impl_->InterruptAxis("native_axis_observation_error");
        impl_->error = exception.what();
        impl_->state = BattleStartupState::Failed;
        return false;
    } catch (...) {
        impl_->InterruptAxis("native_axis_observation_error");
        impl_->state = BattleStartupState::Failed;
        return false;
    }
}

void BattleStartup::RecordAxisSpawn(Object* controller, std::uint32_t card_uid, std::int32_t direction,
                                   bool spawned, std::uint32_t consumed_frame) noexcept {
    if (!AxisOwnsBattleInputs() || controller != impl_->controller || impl_->axis_receipt_terminal) return;
    try {
        impl_->ObserveAxisDeployment(card_uid, direction, spawned, consumed_frame);
    } catch (const std::exception& exception) {
        impl_->InterruptAxis("axis_deployment_observation_failed");
        impl_->error = exception.what();
        impl_->state = BattleStartupState::Failed;
    } catch (...) {
        impl_->InterruptAxis("axis_deployment_observation_failed");
        impl_->state = BattleStartupState::Failed;
    }
}

bool BattleStartup::AxisOwnsBattleInputs() const noexcept {
    return impl_->axis_receipt_session && impl_->axis_receipt_session == impl_->session_number &&
        impl_->state != BattleStartupState::EnvironmentReady && impl_->state != BattleStartupState::Idle;
}

void BattleStartup::WakeForControl() noexcept {
    if (impl_->parked_for_control && impl_->state == BattleStartupState::EnvironmentReady)
        impl_->SetIdleFrameRate(true);
}

void BattleStartup::Tick() {
    ++impl_->update_number;
    try {
        switch (impl_->state) {
        case BattleStartupState::EnvironmentReady:
            if (impl_->park_after_ms && GetTickCount64() >= impl_->park_after_ms)
                impl_->SetIdleFrameRate(true, true);
            break;
        case BattleStartupState::PreparingServices:
            impl_->TickServices();
            break;
        case BattleStartupState::PreparingInput:
            impl_->TickInput();
            break;
        case BattleStartupState::LoadingBattleScene:
        case BattleStartupState::CreatingBattle:
        case BattleStartupState::Ready:
        case BattleStartupState::Running:
        case BattleStartupState::Finished:
            impl_->PollBattle();
            break;
        case BattleStartupState::Cleaning:
            impl_->root_lifetime = Impl::RootLifetime::Cleanup;
            impl_->TickCleaning();
            impl_->root_lifetime = Impl::RootLifetime::Session;
            break;
        default:
            break;
        }
    } catch (const std::exception& exception) {
        impl_->InterruptAxis("battle_initialization_or_runtime_error");
        impl_->error = exception.what();
        impl_->state = BattleStartupState::Failed;
    }
}

bool BattleStartup::Restart() {
    return impl_->RequestCleanup(true);
}

bool BattleStartup::Start(const std::filesystem::path& prepared_battle) {
    if (impl_->state != BattleStartupState::EnvironmentReady) return false;
    impl_->request_error.clear();
    if (prepared_battle.empty() && impl_->configuration.axis) {
        impl_->request_error = "Axis requires a new explicit attempt";
        return false;
    }
    if (prepared_battle.empty() && impl_->session_number == 0) {
        impl_->request_error = "First battle requires a prepared configuration";
        return false;
    }
    auto previous_configuration = impl_->configuration;
    const auto previous_record_decision = impl_->record_decision;
    try {
        if (!prepared_battle.empty()) {
            auto next = ReadPreparedBattle(*impl_->runtime, prepared_battle, impl_->prepared_resources);
            impl_->configuration = std::move(next);
        }
        if (impl_->configuration.axis) {
            impl_->OpenAxisReceipts();
            const auto& axis = *impl_->configuration.axis;
            if (axis.executor == AxisExecutor::NativeManual) {
                const auto reason = ManualAxisUnsupported(axis.actions, Impl::kManualAxisCapabilities);
                if (!reason.empty()) {
                    impl_->AxisReceipt("unsupported", reason);
                    throw std::runtime_error(std::string(reason));
                }
            }
        }
        impl_->PrepareOperationRecord();
        impl_->operation_record_prepared = true;
    } catch (const std::exception& exception) {
        impl_->InterruptAxis("session_start_rejected");
        impl_->axis_receipt_session = 0;
        impl_->configuration = std::move(previous_configuration);
        impl_->ReleaseRoots(impl_->session_roots);
        impl_->replay_journal = nullptr;
        impl_->replay_seed.reset();
        impl_->replay_duel_confirmation_frame.reset();
        impl_->operation_record_prepared = false;
        impl_->record_decision = previous_record_decision;
        impl_->request_error = exception.what();
        return false;
    }
    try {
        impl_->root_lifetime = Impl::RootLifetime::Session;
        impl_->StartNextSession();
        return true;
    } catch (const std::exception& exception) {
        impl_->InterruptAxis("session_start_failed");
        impl_->error = exception.what();
        impl_->state = BattleStartupState::Failed;
        return false;
    }
}

bool BattleStartup::End() {
    return impl_->RequestCleanup(false);
}

bool BattleStartup::ConfirmFailure() {
    const auto [panel, click] = impl_->ConfirmableFailurePanel();
    impl_->failure_confirmation_ready = false;
    if (!panel) return false;
    impl_->step = "original_battle_finished_local";
    impl_->Token(panel, click);
    return true;
}

bool BattleStartup::ExtendResources(const std::filesystem::path& record) {
    if (impl_->state != BattleStartupState::EnvironmentReady) return false;
    impl_->request_error.clear();
    try {
        const auto resources_started = GetTickCount64();
        auto next = ExtendPreparedResources(*impl_->runtime, record, impl_->data_directory,
            impl_->prepared_resources);
        const auto inventory_started = GetTickCount64();
        impl_->root_lifetime = Impl::RootLifetime::Cleanup;
        // Build both replacements before publishing them on Unity's main thread.
        // Use the same keys as the original router's _InitPersistResInfo.
        auto* manager = impl_->Instance("Torappu.Resource.AB", "ABResourceManager");
        auto* router = impl_->Call(manager, "get_router");
        auto* lookup = impl_->NewField(router, "m_persistRefInfo");
        auto* info = impl_->BuildPersistentInventory(next, lookup);
        impl_->runtime->SetStaticField(impl_->Type("Torappu.Resource", "PersistentResInfoEntry"),
                                      "s_info", info);
        impl_->SetReference(router, "m_persistRefInfo", lookup);
        impl_->prepared_resources = std::move(next);
        const auto topic_started = GetTickCount64();
        impl_->PreloadRoguelikeTopicTableIfAvailable(lookup);
        StartupTiming(impl_->log, "extend_resources_done", resources_started,
            " verification_ms=" + std::to_string(inventory_started - resources_started) +
            " inventory_ms=" + std::to_string(topic_started - inventory_started) +
            " topic_ms=" + std::to_string(GetTickCount64() - topic_started));
        impl_->ReleaseRoots(impl_->cleanup_roots);
        impl_->root_lifetime = Impl::RootLifetime::Session;
        return true;
    } catch (const std::exception& exception) {
        impl_->ReleaseRoots(impl_->cleanup_roots);
        impl_->root_lifetime = Impl::RootLifetime::Session;
        impl_->request_error = exception.what();
        return false;
    }
}

std::uint64_t BattleStartup::SessionNumber() const noexcept {
    return impl_->session_number;
}

bool BattleStartup::PresentationComplete() const noexcept {
    return impl_->presentation_complete;
}

bool BattleStartup::FailureConfirmationReady() const noexcept {
    return impl_->failure_confirmation_ready;
}

bool BattleStartup::EnvironmentReady() const noexcept {
    return impl_->environment_ready;
}

const BattleConfiguration& BattleStartup::Configuration() const noexcept { return impl_->configuration; }
std::string_view BattleStartup::LastRequestError() const noexcept { return impl_->request_error; }
std::string_view BattleStartup::LastRecordPath() const noexcept { return impl_->last_record_path; }
std::uint64_t BattleStartup::LastRecordedSession() const noexcept { return impl_->last_recorded_session; }
std::string_view BattleStartup::LastRecordedOutcome() const noexcept { return impl_->last_recorded_outcome; }
std::string_view BattleStartup::RecordDecision() const noexcept { return impl_->record_decision; }
std::string_view BattleStartup::RecordError() const noexcept { return impl_->record_error; }
std::string_view BattleStartup::OperationRecordPath() const noexcept { return impl_->operation_record_path; }
bool BattleStartup::DecideRecord(bool save) { return impl_->DecideOperationRecord(save); }

void BattleStartup::OnDuelSelectionConfirmed(Object* mode, const il2cpp::Method* method,
                                             DuelConfirmCallback original) {
    impl_->ConfirmAndRecordDuelSelection(mode, method, original);
}

std::string_view BattleStartup::ReplayDuelSelection(Object* controller) {
    return impl_->ReplayDuelSelection(controller);
}

void BattleStartup::Shutdown() {
    impl_->InterruptAxis("player_shutdown");
    if (impl_->runtime == nullptr) {
        return;
    }
    // Shutdown can bypass ArchiveSession after an interrupted battle.
    impl_->SetScreenClock(false);
    if (impl_->gather_running && impl_->gather_wrapped_routine != nullptr) {
        impl_->Token(impl_->global_initializer, native::MethodId::StopCoroutine, {impl_->gather_wrapped_routine});
        impl_->gather_running = false;
    }
    if (impl_->cleanup_running && impl_->cleanup_wrapped_routine != nullptr) {
        impl_->Token(impl_->global_initializer, native::MethodId::StopCoroutine, {impl_->cleanup_wrapped_routine});
        impl_->cleanup_running = false;
    }
    if (impl_->random_target_hook_installed) {
        impl_->ExecuteLua("xlua.hotfix(CS.Torappu.Battle.Roguelike.RoguelikeBattleManager, 'Init', nil)");
        impl_->random_target_hook_installed = false;
    }
    if (impl_->seed_hook_installed) {
        impl_->ExecuteLua(R"lua(
xlua.hotfix(CS.Torappu.Battle.BattleUtil, 'GenRandomSeed', nil)
)lua");
        impl_->seed_hook_installed = false;
    }
    if (impl_->finish_hook_installed) {
        impl_->ExecuteLua(R"lua(
xlua.hotfix(CS.Torappu.Battle.UI.UIController.Plugin,
  'HookOnBattleFinishServiceStateEnter', nil)
xlua.hotfix(CS.Torappu.Battle.UI.UIBattleFinishServiceState, 'OnEnter', nil)
)lua");
        impl_->finish_hook_installed = false;
    }
    if (impl_->lua_environment != nullptr) {
        impl_->ExecuteLua("__ark_player_battle_lifecycle = nil");
    }
    impl_->ReleaseRoots(impl_->session_roots);
    impl_->ReleaseRoots(impl_->cleanup_roots);
    impl_->ReleaseScreenAssets();
    impl_->ReleaseRoots(impl_->environment_roots);
    impl_ = std::make_unique<Impl>();
}

BattleStartupState BattleStartup::State() const noexcept {
    return impl_->state;
}

std::string_view BattleStartup::LastStep() const noexcept {
    return impl_->step;
}

std::string_view BattleStartup::LastError() const noexcept {
    return impl_->error;
}

}  // namespace ark
