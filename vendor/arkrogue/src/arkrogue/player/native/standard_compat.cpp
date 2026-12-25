#include "standard_compat.h"
#include "configuration.h"
#include "native_bindings.h"
#include "protocol.h"

#include <array>
#include <atomic>
#include <bit>
#include <cstdint>
#include <filesystem>
#include <initializer_list>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>

namespace ark {
namespace {

using Object = il2cpp::Object;
using NativeCall = void (*)();
struct Type;
static_assert(sizeof(void*) == 8 && sizeof(bool) == 1, "Compatibility requires the verified Win64 ABI");

constexpr char kPopulate[] =
    "UnityEngine.TextGenerator::Populate_Internal_Injected("
    "System.String,UnityEngine.Font,UnityEngine.Color&,System.Int32,System.Single,System.Single,"
    "UnityEngine.FontStyle,System.Boolean,System.Boolean,System.Int32,System.Int32,System.Int32,"
    "System.Int32,System.Boolean,UnityEngine.TextAnchor,System.Single,System.Single,System.Single,"
    "System.Single,System.Boolean,System.Boolean,System.Boolean,System.UInt32&)";
constexpr char kPunctuation[] = "UnityEngine.TextGenerator::SetHgPunctuationLineBreakingRules(System.String)";
constexpr char kDepthCopy[] = "UnityEngine.Camera::set_depthCopy(System.Boolean)";
constexpr char kScalableTarget[] = "UnityEngine.Camera::get_scalableRT()";

// 标准接口：this + 22 个显式参数。Color 只按已核对的 by-ref 地址原样转发。
using StandardPopulate = bool (*)(Object*, Object*, Object*, void*, std::int32_t,
    float, float, std::int32_t, bool, bool, std::int32_t, std::int32_t,
    std::int32_t, std::int32_t, bool, std::int32_t, float, float, float, float,
    bool, bool, std::uint32_t*);

struct CompatibilityState {
    std::atomic<StandardPopulate> populate{nullptr};
    std::atomic<HANDLE> log{nullptr};
    std::atomic_flag text_used = ATOMIC_FLAG_INIT;
    std::atomic_flag punctuation_used = ATOMIC_FLAG_INIT;
    std::atomic_flag depth_used = ATOMIC_FLAG_INIT;
    std::atomic_flag scalable_used = ATOMIC_FLAG_INIT;
    HMODULE unity = nullptr;
    HMODULE game = nullptr;
    DWORD thread = 0;
    bool installed = false;
};

CompatibilityState state;

void Log(std::string_view message) noexcept {
    const HANDLE log = state.log.load(std::memory_order_acquire);
    DWORD written = 0;
    WriteFile(log, message.data(), static_cast<DWORD>(message.size()), &written, nullptr);
    WriteFile(log, "\r\n", 2, &written, nullptr);
    FlushFileBuffers(log);
}

void LogFirst(std::atomic_flag& flag, std::string_view message) noexcept {
    if (!flag.test_and_set(std::memory_order_relaxed)) {
        Log(message);
    }
}

// 原版接口：this + 23 个显式参数；新增标点 bool 位于 out error 之前。
// C++ 编译器负责 Win64 寄存器和栈参数转交，文字对象始终属于标准引擎。
bool Populate(Object* generator, Object* text, Object* font, void* color,
    std::int32_t font_size, float scale, float line_spacing, std::int32_t style,
    bool rich_text, bool best_fit, std::int32_t minimum_size, std::int32_t maximum_size,
    std::int32_t vertical_overflow, std::int32_t horizontal_overflow, bool update_bounds,
    std::int32_t anchor, float extent_x, float extent_y, float pivot_x, float pivot_y,
    bool generate_outside, bool align_geometry, bool punctuation, std::uint32_t* error) {
    LogFirst(state.text_used, punctuation
        ? "standard_compat:first_text punctuation_requested; using_standard_layout"
        : "standard_compat:first_text using_standard_layout");
    const StandardPopulate target = state.populate.load(std::memory_order_acquire);
    return target(generator, text, font, color, font_size, scale, line_spacing, style,
        rich_text, best_fit, minimum_size, maximum_size, vertical_overflow, horizontal_overflow,
        update_bounds, anchor, extent_x, extent_y, pivot_x, pivot_y, generate_outside,
        align_geometry, error);
}

void PunctuationRules(Object* payload) {
    static_cast<void>(payload);
    // 本阶段明确使用标准排版，不把忽略原版规则描述为完整标点兼容。
    LogFirst(state.punctuation_used,
        "standard_compat:first_punctuation original_rules_not_applied; using_standard_layout");
}

void DepthCopy(Object* camera, bool enabled) {
    static_cast<void>(camera);
    static_cast<void>(enabled);
    // 只不提供原版额外的 depthCopy；原版另设的 depthTextureMode 和常规渲染仍生效。
    LogFirst(state.depth_used,
        "standard_compat:first_depth_copy original_extra_copy_not_supplied");
}

bool ScalableTarget(Object* camera) {
    static_cast<void>(camera);
    // false 让原版后处理继续使用相机正常像素尺寸，不关闭整个后处理或画布。
    LogFirst(state.scalable_used,
        "standard_compat:first_scalable_rt standard_pixel_dimensions");
    return false;
}

template <typename Function>
Function RequireExport(HMODULE module, const char* name) {
    const FARPROC pointer = GetProcAddress(module, name);
    if (pointer == nullptr) {
        throw std::runtime_error(std::string("Compatibility export missing: ") + name);
    }
    return std::bit_cast<Function>(pointer);
}

struct PublicApi {
    void (*add)(const char*, NativeCall);
    NativeCall (*resolve)(const char*);
    const Type* (*parameter)(const il2cpp::Method*, std::uint32_t);
    const Type* (*result)(const il2cpp::Method*);
    char* (*type_name)(const Type*);
    void (*release)(void*);
};

std::string TypeName(const PublicApi& api, const Type* type) {
    std::unique_ptr<char, decltype(api.release)> name(api.type_name(type), api.release);
    if (!name) {
        throw std::runtime_error("Compatibility metadata type name is unavailable");
    }
    return name.get();
}

void CheckMethod(il2cpp::Runtime& runtime, const PublicApi& api, il2cpp::Class* type,
    const char* name, bool is_static, std::string_view result,
    std::span<const std::string_view> parameters) {
    const il2cpp::Method* method = runtime.FindMethod(type, name, parameters.size(), is_static);
    if (TypeName(api, api.result(method)) != result) {
        throw std::runtime_error(std::string("Compatibility return type mismatch: ") + name);
    }
    for (std::size_t index = 0; index < parameters.size(); ++index) {
        if (TypeName(api, api.parameter(method, static_cast<std::uint32_t>(index))) != parameters[index]) {
            throw std::runtime_error(std::string("Compatibility parameter mismatch: ") + name +
                " argument=" + std::to_string(index));
        }
    }
}

std::filesystem::path ModulePath(HMODULE module) {
    std::array<wchar_t, 32768> filename{};
    const DWORD length = GetModuleFileNameW(module, filename.data(), static_cast<DWORD>(filename.size()));
    if (length == 0 || length == filename.size()) {
        throw std::runtime_error("Compatibility module path is unavailable");
    }
    return filename.data();
}

}  // namespace

void InstallStandardCompatibility(il2cpp::Runtime& runtime, HMODULE unity, HANDLE log) {
    const HMODULE game = GetModuleHandleW(L"GameAssembly.dll");
    if (unity == nullptr || game == nullptr || log == nullptr || log == INVALID_HANDLE_VALUE) {
        throw std::runtime_error("Compatibility requires the loaded Player modules and a valid log");
    }
    if (state.installed) {
        if (state.unity != unity || state.game != game || state.thread != GetCurrentThreadId()) {
            throw std::runtime_error("Compatibility is already bound to another Player or thread");
        }
        return;
    }
    if (FileSha256(ModulePath(unity)) != native::StandardUnitySha256 ||
        CachedPeImageSha256(ModulePath(game)) != RuntimeBinaryPeSha256) {
        throw std::runtime_error("Unsupported UnityPlayer/GameAssembly compatibility identity");
    }

    const PublicApi api{
        RequireExport<decltype(PublicApi::add)>(game, "il2cpp_add_internal_call"),
        RequireExport<decltype(PublicApi::resolve)>(game, "il2cpp_resolve_icall"),
        RequireExport<decltype(PublicApi::parameter)>(game, "il2cpp_method_get_param"),
        RequireExport<decltype(PublicApi::result)>(game, "il2cpp_method_get_return_type"),
        RequireExport<decltype(PublicApi::type_name)>(game, "il2cpp_type_get_name"),
        RequireExport<decltype(PublicApi::release)>(game, "il2cpp_free"),
    };
    auto* text_type = runtime.FindClass("UnityEngine", "TextGenerator", "UnityEngine.TextRenderingModule");
    constexpr std::array<std::string_view, 23> text_parameters{
        "System.String", "UnityEngine.Font", "UnityEngine.Color&", "System.Int32", "System.Single",
        "System.Single", "UnityEngine.FontStyle", "System.Boolean", "System.Boolean", "System.Int32",
        "System.Int32", "System.Int32", "System.Int32", "System.Boolean", "UnityEngine.TextAnchor",
        "System.Single", "System.Single", "System.Single", "System.Single", "System.Boolean",
        "System.Boolean", "System.Boolean", "System.UInt32&",
    };
    constexpr std::array<std::string_view, 1> string_parameter{"System.String"};
    constexpr std::array<std::string_view, 1> bool_parameter{"System.Boolean"};
    CheckMethod(runtime, api, text_type, "Populate_Internal_Injected", false, "System.Boolean", text_parameters);
    CheckMethod(runtime, api, text_type, "SetHgPunctuationLineBreakingRules", true, "System.Void", string_parameter);
    auto* camera_type = runtime.FindClass("UnityEngine", "Camera", "UnityEngine.CoreModule");
    CheckMethod(runtime, api, camera_type, "set_depthCopy", false, "System.Void", bool_parameter);
    CheckMethod(runtime, api, camera_type, "get_scalableRT", false, "System.Boolean", {});

    // Unity registers this standard call during startup. Only accept code owned by the verified engine.
    void* standard = runtime.ResolveICall(kPopulate);
    if (!il2cpp::IsExecutableImageAddress(unity, standard)) {
        throw std::runtime_error("Standard TextGenerator ICall is not executable UnityPlayer code");
    }
    for (const char* missing : {kPunctuation, kDepthCopy, kScalableTarget}) {
        if (api.resolve(missing) != nullptr) {
            throw std::runtime_error(std::string("Compatibility ICall already has an unexpected implementation: ") + missing);
        }
    }

    state.log.store(log, std::memory_order_release);
    state.populate.store(std::bit_cast<StandardPopulate>(standard), std::memory_order_release);
    const std::array bindings{
        std::pair{kPopulate, std::bit_cast<NativeCall>(&Populate)},
        std::pair{kPunctuation, std::bit_cast<NativeCall>(&PunctuationRules)},
        std::pair{kDepthCopy, std::bit_cast<NativeCall>(&DepthCopy)},
        std::pair{kScalableTarget, std::bit_cast<NativeCall>(&ScalableTarget)},
    };
    for (const auto& [name, function] : bindings) {
        api.add(name, function);
        if (runtime.ResolveICall(name) != std::bit_cast<void*>(function)) {
            throw std::runtime_error(std::string("Compatibility ICall registration failed: ") + name);
        }
    }
    state.unity = unity;
    state.game = game;
    state.thread = GetCurrentThreadId();
    state.installed = true;
    Log("standard_compat:registered text_23_to_22; original_punctuation_rules_not_applied; camera_extension_limits");
}

}  // namespace ark
