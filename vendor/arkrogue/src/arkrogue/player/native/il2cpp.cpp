#include "il2cpp.h"
#include "native_bindings.h"

#include <algorithm>
#include <array>
#include <bit>
#include <cstring>
#include <limits>
#include <map>
#include <tuple>
#include <stdexcept>
#include <utility>

namespace ark::il2cpp {
namespace {

static_assert(sizeof(void*) == 8, "This adapter requires Win64");
struct Domain;
struct Assembly;
struct Image;
struct Type;
struct Thread;
using ICall = void (*)();
constexpr std::uint32_t kStatic = 0x10;
constexpr std::uint32_t kLiteral = 0x40;
constexpr std::uint32_t kVirtual = 0x40;

// 公开 C API 签名依据 Unity 2021.3.39f1 的 il2cpp-api-functions.h。
// 只声明本项目使用的接口，不引入 SDK 内部结构或实现。
#define ARK_IL2CPP_API(X) \
    X(Domain*, domain_get, ()) \
    X(const Assembly**, domain_get_assemblies, (const Domain*, std::size_t*)) \
    X(const Image*, assembly_get_image, (const Assembly*)) \
    X(const char*, image_get_name, (const Image*)) \
    X(Class*, class_from_name, (const Image*, const char*, const char*)) \
    X(Class*, class_from_il2cpp_type, (const Type*)) \
    X(const char*, class_get_name, (Class*)) \
    X(const char*, class_get_namespace, (Class*)) \
    X(Class*, class_get_parent, (Class*)) \
    X(Class*, class_get_nested_types, (Class*, void**)) \
    X(const Method*, class_get_methods, (Class*, void**)) \
    X(Field*, class_get_fields, (Class*, void**)) \
    X(Field*, class_get_field_from_name, (Class*, const char*)) \
    X(const Type*, class_get_type, (Class*)) \
    X(int, class_get_flags, (const Class*)) \
    X(bool, class_is_generic, (const Class*)) \
    X(bool, class_is_inflated, (const Class*)) \
    X(bool, class_is_valuetype, (const Class*)) \
    X(bool, class_is_assignable_from, (Class*, Class*)) \
    X(int, class_get_rank, (const Class*)) \
    X(Class*, class_get_element_class, (Class*)) \
    X(std::int32_t, class_value_size, (Class*, std::uint32_t*)) \
    X(const char*, method_get_name, (const Method*)) \
    X(Class*, method_get_class, (const Method*)) \
    X(std::uint32_t, method_get_param_count, (const Method*)) \
    X(const Type*, method_get_return_type, (const Method*)) \
    X(const Type*, method_get_param, (const Method*, std::uint32_t)) \
    X(std::uint32_t, method_get_flags, (const Method*, std::uint32_t*)) \
    X(bool, method_is_generic, (const Method*)) \
    X(bool, method_is_inflated, (const Method*)) \
    X(Object*, object_new, (const Class*)) \
    X(Class*, object_get_class, (Object*)) \
    X(const Method*, object_get_virtual_method, (Object*, const Method*)) \
    X(void*, object_unbox, (Object*)) \
    X(Object*, runtime_invoke, (const Method*, void*, void**, Object**)) \
    X(void, runtime_object_init_exception, (Object*, Object**)) \
    X(int, field_get_flags, (Field*)) \
    X(Class*, field_get_parent, (Field*)) \
    X(const char*, field_get_name, (Field*)) \
    X(std::size_t, field_get_offset, (Field*)) \
    X(const Type*, field_get_type, (Field*)) \
    X(void, field_get_value, (Object*, Field*, void*)) \
    X(Object*, field_get_value_object, (Field*, Object*)) \
    X(void, field_set_value, (Object*, Field*, void*)) \
    X(void, field_static_get_value, (Field*, void*)) \
    X(void, field_static_set_value, (Field*, void*)) \
    X(Object*, string_new_len, (const char*, std::uint32_t)) \
    X(std::int32_t, string_length, (Object*)) \
    X(const wchar_t*, string_chars, (Object*)) \
    X(Object*, array_new, (Class*, std::uintptr_t)) \
    X(std::uint32_t, array_length, (Object*)) \
    X(Object*, type_get_object, (const Type*)) \
    X(int, type_get_type, (const Type*)) \
    X(char*, type_get_name, (const Type*)) \
    X(void, free, (void*)) \
    X(Thread*, thread_current, ()) \
    X(Thread*, thread_attach, (Domain*)) \
    X(void, format_exception, (const Object*, char*, int)) \
    X(void, format_stack_trace, (const Object*, char*, int)) \
    X(ICall, resolve_icall, (const char*)) \
    X(std::uint32_t, gchandle_new, (Object*, bool)) \
    X(Object*, gchandle_get_target, (std::uint32_t)) \
    X(void, gchandle_free, (std::uint32_t))

template <typename Function>
Function Export(HMODULE module, const char* name) {
    const FARPROC address = GetProcAddress(module, name);
    if (address == nullptr) {
        throw std::runtime_error(std::string("IL2CPP export missing: ") + name);
    }
    return std::bit_cast<Function>(address);
}

std::string Identifier(std::string_view text) {
    if (text.find('\0') != std::string_view::npos) {
        throw std::runtime_error("IL2CPP identifier contains an embedded null");
    }
    return std::string(text);
}

std::string_view ImageName(std::string_view name) {
    return name.ends_with(".dll") ? name.substr(0, name.size() - 4) : name;
}

constexpr std::array<native::MethodBinding, static_cast<std::size_t>(native::MethodId::Count)> bound_methods{{
#define ARK_METHOD(id, ...) {__VA_ARGS__},
#define ARK_HOOK(...)
#define ARK_VALUE(...)
#include "native_bindings.inl"
#undef ARK_METHOD
#undef ARK_HOOK
#undef ARK_VALUE
}};

constexpr std::array<native::MethodBinding, static_cast<std::size_t>(native::HookId::Count)> bound_hooks{{
#define ARK_METHOD(...)
#define ARK_HOOK(id, ...) {__VA_ARGS__},
#define ARK_VALUE(...)
#include "native_bindings.inl"
#undef ARK_METHOD
#undef ARK_HOOK
#undef ARK_VALUE
}};

struct ValueLayout {
    std::string_view image;
    std::string_view owner;
    std::size_t size;
    std::uint32_t alignment;
    std::string_view fields;
};

constexpr std::array value_layouts{
#define ARK_METHOD(...)
#define ARK_HOOK(...)
#define ARK_VALUE(...) ValueLayout{__VA_ARGS__},
#include "native_bindings.inl"
#undef ARK_METHOD
#undef ARK_HOOK
#undef ARK_VALUE
};

// IL2CPP display names omit generic arity and use dots for nested types.
std::string RuntimeTypeName(std::string_view declaration) {
    std::string name;
    for (std::size_t index = 0; index < declaration.size(); ++index) {
        const char ch = declaration[index];
        if (ch == '`') {
            while (index + 1 < declaration.size() && declaration[index + 1] >= '0' &&
                    declaration[index + 1] <= '9') ++index;
        } else {
            name.push_back(ch == '+' || ch == '/' ? '.' : ch);
        }
    }
    return name;
}

// Split at depth zero so a constructed generic type remains one parameter.
std::string_view NextType(std::string_view& values) {
    std::size_t depth = 0;
    std::size_t end = 0;
    for (; end < values.size(); ++end) {
        if (values[end] == '<') ++depth;
        if (values[end] == '>') --depth;
        if (values[end] == ',' && depth == 0) break;
    }
    const auto part = values.substr(0, end);
    values.remove_prefix(end == values.size() ? end : end + 1);
    return part;
}

}  // namespace

bool IsExecutableImageAddress(HMODULE module, const void* address) {
    MEMORY_BASIC_INFORMATION region{};
    if (module == nullptr || address == nullptr ||
            VirtualQuery(address, &region, sizeof(region)) != sizeof(region) ||
            region.AllocationBase != module || region.Type != MEM_IMAGE ||
            region.State != MEM_COMMIT || (region.Protect & PAGE_GUARD) != 0) {
        return false;
    }
    switch (region.Protect & 0xff) {
    case PAGE_EXECUTE:
    case PAGE_EXECUTE_READ:
    case PAGE_EXECUTE_READWRITE:
    case PAGE_EXECUTE_WRITECOPY:
        return true;
    default:
        return false;
    }
}

struct Runtime::Api {
    HMODULE module = nullptr;
#define DECLARE_API(result, name, args) result (*name) args = nullptr;
    ARK_IL2CPP_API(DECLARE_API)
#undef DECLARE_API
    // Successful lookups only. All keys own their strings. IL2CPP metadata
    // has runtime lifetime, unlike the live objects passed to Call/GetField.
    using ClassKey = std::tuple<std::string, std::string, std::string>;
    using FieldKey = std::tuple<Class*, std::string>;
    using MethodKey = std::tuple<Class*, std::string, std::size_t, bool>;
    std::map<ClassKey, Class*, std::less<>> classes;
    std::map<FieldKey, Field*, std::less<>> fields;
    Field* screen_frame = nullptr;
    // Small per-domain cache for repeated instance reads. Slots contain only
    // validated metadata. No Object*, field value or borrowed caller text.
    struct FieldRead {
        Class* receiver = nullptr;
        Field* field = nullptr;
        std::string name;
        std::size_t size = 0;
    };
    std::array<std::array<FieldRead, 4>, 128> reads{};
    Class* string_class = nullptr;
    std::map<MethodKey, const Method*, std::less<>> methods;
    const Method* array_get_value_int32 = nullptr;
    std::array<const Method*, bound_methods.size()> native_methods{};
    std::array<std::uintptr_t, bound_hooks.size()> native_hook_addresses{};
};

Runtime::Runtime() = default;
Runtime::~Runtime() = default;

void Runtime::Bind(HMODULE module) {
    if (module == nullptr || api_) {
        throw std::runtime_error("IL2CPP Bind requires a loaded module and an unbound Runtime");
    }
    auto candidate = std::make_unique<Api>();
    candidate->module = module;
#define BIND_API(result, name, args) \
    candidate->name = Export<decltype(candidate->name)>(module, "il2cpp_" #name);
    ARK_IL2CPP_API(BIND_API)
#undef BIND_API
#undef ARK_IL2CPP_API
    api_ = std::move(candidate);
}

void Runtime::AttachCurrentUnityThread() {
    if (!api_) {
        throw std::runtime_error("IL2CPP Runtime is not bound");
    }
    if (owner_thread_ != 0 && owner_thread_ != GetCurrentThreadId()) {
        throw std::runtime_error("IL2CPP Runtime is already assigned to another Unity thread");
    }
    Domain* domain = api_->domain_get();
    if (domain == nullptr) {
        throw std::runtime_error("IL2CPP domain is not initialized");
    }
    if (api_->thread_current() == nullptr && api_->thread_attach(domain) == nullptr) {
        throw std::runtime_error("IL2CPP could not attach the current Unity thread");
    }
    owner_thread_ = GetCurrentThreadId();
}

Runtime::Api& Runtime::GetApi() const {
    if (!api_ || owner_thread_ == 0 || owner_thread_ != GetCurrentThreadId()) {
        throw std::runtime_error("IL2CPP operation requires the assigned Unity thread");
    }
    return *api_;
}

std::string Runtime::ClassName(Class* type) const {
    auto& api = GetApi();
    if (type == nullptr) {
        return "<null class>";
    }
    const char* namesp = api.class_get_namespace(type);
    const char* name = api.class_get_name(type);
    const std::string prefix = namesp != nullptr ? namesp : "";
    return prefix + (prefix.empty() ? "" : ".") + (name != nullptr ? name : "<unnamed>");
}

Class* Runtime::FindClass(std::string_view namesp, std::string_view type,
                          std::string_view image) const {
    auto& api = GetApi();
    const auto key = std::tuple{namesp, type, image};
    if (const auto found = api.classes.find(key); found != api.classes.end()) return found->second;
    const auto space = Identifier(namesp);
    const auto requested = Identifier(type);
    const auto image_name = Identifier(image);
    if (requested.empty() || image_name.empty()) {
        throw std::runtime_error("IL2CPP class and image names cannot be empty");
    }
    std::size_t count = 0;
    const Assembly** assemblies = api.domain_get_assemblies(api.domain_get(), &count);
    const Image* selected = nullptr;
    for (std::size_t i = 0; i < count; ++i) {
        const Image* current = api.assembly_get_image(assemblies[i]);
        if (current != nullptr && ImageName(api.image_get_name(current)) == ImageName(image_name)) {
            selected = current;
            break;
        }
    }
    if (selected == nullptr) {
        throw std::runtime_error("IL2CPP image not loaded: " + image_name);
    }
    std::size_t end = requested.find_first_of("+/");
    Class* result = api.class_from_name(selected, space.c_str(), requested.substr(0, end).c_str());
    while (result != nullptr && end != std::string::npos) {
        const std::size_t begin = end + 1;
        end = requested.find_first_of("+/", begin);
        auto nested_name = std::string_view(requested).substr(begin, end - begin);
        const bool match_prefix = nested_name.ends_with('*');
        if (match_prefix) nested_name.remove_suffix(1);
        Class* nested = nullptr;
        void* iterator = nullptr;
        while (Class* candidate = api.class_get_nested_types(result, &iterator)) {
            const std::string_view candidate_name = api.class_get_name(candidate);
            if (match_prefix ? !candidate_name.starts_with(nested_name) : candidate_name != nested_name) {
                continue;
            }
            if (nested != nullptr) {
                throw std::runtime_error("IL2CPP nested class is ambiguous: " +
                    space + "." + requested + " in " + image_name);
            }
            nested = candidate;
        }
        result = nested;
    }
    if (result == nullptr) {
        throw std::runtime_error("IL2CPP class not found: " + space + "." + requested + " in " + image_name);
    }
    api.classes.emplace(key, result);
    return result;
}

bool Runtime::IsInstance(Object* object, Class* type) const {
    return object != nullptr && IsAssignable(type, GetObjectClass(object));
}

bool Runtime::IsAssignable(Class* base, Class* type) const {
    return base && type && GetApi().class_is_assignable_from(base, type);
}

Class* Runtime::ArrayElementClass(Class* type) const {
    auto& api = GetApi();
    return api.class_get_rank(type) == 1 ? api.class_get_element_class(type) : nullptr;
}

std::size_t Runtime::ArrayLength(Object* array) const {
    if (!array) return 0;
    auto& api = GetApi();
    if (api.class_get_rank(GetObjectClass(array)) != 1) {
        throw std::runtime_error("IL2CPP ArrayLength requires a one-dimensional array");
    }
    return api.array_length(array);
}

Class* Runtime::GetObjectClass(Object* object) const {
    auto& api = GetApi();
    if (object == nullptr) {
        throw std::runtime_error("IL2CPP object is null");
    }
    return api.object_get_class(object);
}

Field* Runtime::FindField(Class* type, std::string_view name) const {
    auto& api = GetApi();
    const auto key = std::tuple{type, name};
    if (const auto found = api.fields.find(key); found != api.fields.end()) return found->second;
    const auto field_name = Identifier(name);
    for (Class* current = type; current != nullptr; current = api.class_get_parent(current)) {
        if (Field* field = api.class_get_field_from_name(current, field_name.c_str())) {
            api.fields.emplace(key, field);
            return field;
        }
    }
    throw std::runtime_error("IL2CPP field not found: " + ClassName(type) + "." + field_name);
}

Class* Runtime::FieldClass(Class* type, std::string_view field) const {
    auto& api = GetApi();
    Class* result = api.class_from_il2cpp_type(api.field_get_type(FindField(type, field)));
    if (result == nullptr) {
        throw std::runtime_error("IL2CPP field type unavailable: " + ClassName(type) + "." + Identifier(field));
    }
    return result;
}

std::size_t Runtime::ValueSize(Class* type) const {
    auto& api = GetApi();
    if (type == nullptr || !api.class_is_valuetype(type)) {
        throw std::runtime_error("IL2CPP ValueSize requires a value type: " + ClassName(type));
    }
    std::uint32_t alignment = 0;
    const std::int32_t size = api.class_value_size(type, &alignment);
    if (size <= 0) {
        throw std::runtime_error("IL2CPP value size is invalid: " + ClassName(type));
    }
    return static_cast<std::size_t>(size);
}

Object* Runtime::New(Class* type, bool construct) const {
    auto& api = GetApi();
    if (type == nullptr || (api.class_get_flags(type) & 0xa0) != 0 ||
        (api.class_is_generic(type) && !api.class_is_inflated(type))) {
        throw std::runtime_error("IL2CPP class cannot be instantiated: " + ClassName(type));
    }
    if (construct) {
        static_cast<void>(FindMethod(type, ".ctor", 0));
    }
    Initialize(type);
    Object* object = api.object_new(type);
    if (object == nullptr) {
        throw std::runtime_error("IL2CPP allocation failed: " + ClassName(type));
    }
    if (construct) {
        Object* exception = nullptr;
        api.runtime_object_init_exception(object, &exception);
        if (exception != nullptr) {
            ThrowManaged(ClassName(type) + ".ctor", exception);
        }
    }
    return object;
}

std::vector<std::byte> Runtime::ConstructNullableValue(Class* nullable_type, Object* boxed_value) const {
    auto& api = GetApi();
    if (nullable_type == nullptr || !api.class_is_valuetype(nullable_type) ||
        !api.class_is_inflated(nullable_type) || ClassName(nullable_type) != "System.Nullable`1") {
        throw std::runtime_error("IL2CPP nullable construction requires a closed System.Nullable<T>");
    }
    Class* value_type = GetObjectClass(boxed_value);
    const Method* constructor = FindMethod(nullable_type, ".ctor", 1);
    if (!api.class_is_valuetype(value_type) || api.method_get_class(constructor) != nullable_type ||
        api.class_from_il2cpp_type(api.method_get_param(constructor, 0)) != value_type) {
        throw std::runtime_error("IL2CPP nullable constructor argument does not match: " + ClassName(value_type));
    }
    Initialize(nullable_type);
    std::vector<std::byte> value(ValueSize(nullable_type));
    std::array<void*, 1> arguments{Unbox(boxed_value)};
    Object* exception = nullptr;
    // runtime_invoke 的值类型 receiver 是未装箱数据；object_new 会改为底层类型。
    api.runtime_invoke(constructor, value.data(), arguments.data(), &exception);
    if (exception != nullptr) {
        ThrowManaged(ClassName(nullable_type) + ".ctor", exception);
    }
    return value;
}

const Method* Runtime::FindMethod(Class* type, std::string_view name, std::size_t argc,
                                  bool is_static) const {
    auto& api = GetApi();
    const auto key = std::tuple{type, name, argc, is_static};
    if (const auto cached = api.methods.find(key); cached != api.methods.end()) return cached->second;
    const auto method_name = Identifier(name);
    for (Class* current = type; current != nullptr; current = api.class_get_parent(current)) {
        const Method* found = nullptr;
        void* iterator = nullptr;
        while (const Method* method = api.class_get_methods(current, &iterator)) {
            if (method_name != api.method_get_name(method) || api.method_get_param_count(method) != argc ||
                ((api.method_get_flags(method, nullptr) & kStatic) != 0) != is_static ||
                (api.method_is_generic(method) && !api.method_is_inflated(method))) {
                continue;
            }
            if (found != nullptr) {
                throw std::runtime_error("IL2CPP method is ambiguous: " + ClassName(current) + "." + method_name);
            }
            found = method;
        }
        if (found != nullptr) {
            api.methods.emplace(key, found);
            return found;
        }
        if (method_name == ".ctor" || method_name == ".cctor") {
            break;
        }
    }
    throw std::runtime_error("IL2CPP method not found: " + ClassName(type) + "." + method_name +
                             " (arguments=" + std::to_string(argc) + ")");
}

const Method* Runtime::FindBoundMethod(native::MethodId binding) const {
    const auto* method = GetApi().native_methods.at(static_cast<std::size_t>(binding));
    if (method == nullptr) throw std::runtime_error("Original native bindings have not been resolved");
    return method;
}

Object* Runtime::ReadModifier(void* modifier, native::MethodId getter) const {
    const auto& binding = bound_methods.at(static_cast<std::size_t>(getter));
    auto& api = GetApi();
    const auto* method = FindBoundMethod(getter);
    if (!modifier || binding.owner != "Torappu.Battle.Modifier" || binding.is_static ||
        !binding.parameters.empty() || !binding.name.starts_with("get_") ||
        !api.class_is_valuetype(api.method_get_class(method))) {
        throw std::runtime_error("Expected a bound Modifier value getter");
    }
    // Same invocation convention as Runtime::Call after unboxing a value type.
    // Modifier contains managed references; never copy or retain the struct.
    Object* exception = nullptr;
    auto* result = api.runtime_invoke(method, modifier, nullptr, &exception);
    if (exception) ThrowManaged(binding.name, exception);
    return result;
}

std::uintptr_t Runtime::BoundHookAddress(native::HookId binding) const {
    const auto address = GetApi().native_hook_addresses.at(static_cast<std::size_t>(binding));
    if (address == 0) throw std::runtime_error("Original native hooks have not been resolved");
    return address;
}

const void* Runtime::ValueReader(Object* receiver, const Method*& method, std::string_view expected,
                                 std::size_t size) const {
    return PropertyReader(receiver, method, expected, size, false);
}

const void* Runtime::ReferenceReader(Object* receiver, const Method*& method, std::string_view expected) const {
    return PropertyReader(receiver, method, expected, 0, true);
}

const void* Runtime::PropertyReader(Object* receiver, const Method*& method, std::string_view expected,
                                    std::size_t size, bool reference) const {
    // Same domain, dispatch and verified Unity ABI as ResolveNativeBindings.
    // This only accepts closed zero-argument getters on reference types.
    auto& api = GetApi();
    if (!method || !receiver) return nullptr;
    if (api.method_get_flags(method, nullptr) & kVirtual) {
        auto* target = api.object_get_virtual_method(receiver, method);
        if (!target) return nullptr;
        method = target;
    }
    if (!method || (api.method_get_flags(method, nullptr) & kStatic) ||
        api.method_get_param_count(method)!=0 || api.method_is_generic(method) ||
        api.method_is_inflated(method)) return nullptr;
    auto* owner = api.method_get_class(method);
    if (!owner || api.class_is_valuetype(owner) ||
        !api.class_is_assignable_from(owner, GetObjectClass(receiver))) return nullptr;
    const auto* result = api.method_get_return_type(method);
    std::unique_ptr<char, decltype(api.free)> name(api.type_get_name(result), api.free);
    if (!name || RuntimeTypeName(name.get()) != expected)
        throw std::runtime_error("Unexpected screen value getter result for " + std::string(api.method_get_name(method)));
    auto* cls = api.class_from_il2cpp_type(result);
    if (!cls || (reference ? (api.class_is_valuetype(cls) ||
            !std::string_view(api.method_get_name(method)).starts_with("get_")) :
            (!api.class_is_valuetype(cls) || ValueSize(cls) != size)))
        throw std::runtime_error("Unexpected screen value getter layout");
    const void* address = nullptr;
    std::memcpy(&address, method, sizeof(address));
    return IsExecutableImageAddress(api.module, address) ? address : nullptr;
}

// These instance methods have exact signatures in native_bindings.
// Use the existing resolver and invocation fallback on unusual receivers.
const void* Runtime::PoseReader(Object* receiver, native::MethodId binding) const {
    if (!receiver || (binding != native::MethodId::ReadCurrentTrack &&
                      binding != native::MethodId::GetCost &&
                      binding != native::MethodId::GetLifePoint &&
                      binding != native::MethodId::SkillIsOpTriggerable &&
                      binding != native::MethodId::PoseChild)) return nullptr;
    const auto* method = FindBoundMethod(binding);
    auto& api = GetApi();
    if ((api.method_get_flags(method, nullptr) & (kVirtual | kStatic)) ||
        api.method_is_generic(method) || api.method_is_inflated(method) ||
        api.method_get_param_count(method) != 1 ||
        api.method_get_class(method) != GetObjectClass(receiver)) return nullptr;
    const void* address = nullptr;
    std::memcpy(&address, method, sizeof(address));
    return IsExecutableImageAddress(api.module, address) ? address : nullptr;
}

void Runtime::ResolveNativeBindings() const {
    auto& api = GetApi();
    const auto find_class = [&](std::string_view image, std::string_view owner) {
        const auto outer = owner.substr(0, owner.find_first_of("+/"));
        const auto separator = outer.rfind('.');
        if (separator == std::string_view::npos) return FindClass("", owner, image);
        return FindClass(owner.substr(0, separator), owner.substr(separator + 1), image);
    };
    const auto type_name = [&](const Type* type) {
        std::unique_ptr<char, decltype(api.free)> value(api.type_get_name(type), api.free);
        if (!value) throw std::runtime_error("Original IL2CPP type name is unavailable");
        return RuntimeTypeName(value.get());
    };
    const auto resolve_method = [&](const native::MethodBinding& binding) {
        const auto label = std::string(binding.image) + ":" + std::string(binding.owner) + "." +
            std::string(binding.name) + "(" + std::string(binding.parameters) + ") -> " +
            std::string(binding.result);
        try {
            auto* owner = find_class(binding.image, binding.owner);
            const auto expected_result = RuntimeTypeName(binding.result);
            std::vector<std::string> expected_parameters;
            auto parameters = binding.parameters;
            while (!parameters.empty()) {
                expected_parameters.push_back(RuntimeTypeName(NextType(parameters)));
            }

            const Method* found = nullptr;
            void* iterator = nullptr;
            while (const Method* method = api.class_get_methods(owner, &iterator)) {
                if (binding.name != api.method_get_name(method) || api.method_get_class(method) != owner ||
                        binding.is_static != ((api.method_get_flags(method, nullptr) & kStatic) != 0) ||
                        api.method_get_param_count(method) != expected_parameters.size() ||
                        (api.method_is_generic(method) && !api.method_is_inflated(method)) ||
                        type_name(api.method_get_return_type(method)) != expected_result) {
                    continue;
                }
                std::uint32_t index = 0;
                while (index < expected_parameters.size() &&
                        type_name(api.method_get_param(method, index)) == expected_parameters[index]) {
                    ++index;
                }
                if (index != expected_parameters.size()) continue;
                if (found != nullptr) throw std::runtime_error("method signature is ambiguous");
                found = method;
            }
            if (found == nullptr) throw std::runtime_error("method signature not found");
            return found;
        } catch (const std::exception& error) {
            throw std::runtime_error("Original native binding " + label + ": " + error.what());
        }
    };

    const bool experiment = GetEnvironmentVariableW(L"ARKROGUE_EXPERIMENT", nullptr, 0) != 0;
    decltype(api.native_methods) methods{};
    for (std::size_t index = 0; index < bound_methods.size(); ++index) {
        const auto id = static_cast<native::MethodId>(index);
        if (!experiment && id >= native::MethodId::ExperimentModifierSource &&
            id <= native::MethodId::ExperimentAbilityOwner) continue;
        methods[index] = resolve_method(bound_methods[index]);
    }
    decltype(api.native_hook_addresses) hook_addresses{};
    for (std::size_t index = 0; index < bound_hooks.size(); ++index) {
        const auto id = static_cast<native::HookId>(index);
        if (!experiment && id >= native::HookId::ExperimentEnemyReachedExit &&
            id <= native::HookId::ExperimentHitTarget) continue;
        const auto& binding = bound_hooks[index];
        const auto* method = resolve_method(binding);
        // MethodInfo belongs to the hash-checked Unity 2021.3.39f1 Win64 runtime.
        // Its first field is methodPointer. Read its representation without aliasing the opaque type.
        const void* address = nullptr;
        std::memcpy(&address, method, sizeof(address));
        if (!IsExecutableImageAddress(api.module, address)) {
            throw std::runtime_error("Original hook does not point to executable GameAssembly code: " +
                std::string(binding.owner) + "." + std::string(binding.name));
        }
        hook_addresses[index] = reinterpret_cast<std::uintptr_t>(address);
    }
    for (const auto& layout : value_layouts) {
        auto* type = find_class(layout.image, layout.owner);
        std::uint32_t alignment = 0;
        const auto size = api.class_value_size(type, &alignment);
        if (!api.class_is_valuetype(type) || size < 0 || static_cast<std::size_t>(size) != layout.size ||
                alignment != layout.alignment) {
            throw std::runtime_error("Original value layout differs: " + std::string(layout.owner) +
                " size=" + std::to_string(size) + " alignment=" + std::to_string(alignment));
        }
        auto fields = layout.fields;
        while (!fields.empty()) {
            const auto field = NextType(fields);
            const auto first = field.find(':');
            const auto last = field.rfind(':');
            const auto name = field.substr(0, first);
            auto* declared = FindField(type, name);
            const auto field_type = type_name(api.field_get_type(declared));
            if (field_type != RuntimeTypeName(field.substr(first + 1, last - first - 1)) ||
                    std::to_string(api.field_get_offset(declared)) != field.substr(last + 1)) {
                throw std::runtime_error("Original value layout field differs: " + std::string(layout.owner) +
                    "." + std::string(name));
            }
        }
    }
    api.native_methods = methods;
    api.native_hook_addresses = hook_addresses;
}

Class* Runtime::ParameterClass(const Method* method, std::uint32_t index) const {
    auto& api = GetApi();
    if (method == nullptr || index >= api.method_get_param_count(method)) {
        throw std::runtime_error("IL2CPP method parameter index is invalid");
    }
    auto* result = api.class_from_il2cpp_type(api.method_get_param(method, index));
    if (result == nullptr) {
        throw std::runtime_error("IL2CPP method parameter class is unavailable");
    }
    return result;
}

Object* Runtime::ParameterType(const Method* method, std::uint32_t index) const {
    auto& api = GetApi();
    if (method == nullptr || index >= api.method_get_param_count(method)) {
        throw std::runtime_error("IL2CPP method parameter index is invalid");
    }
    Object* result = api.type_get_object(api.method_get_param(method, index));
    if (result == nullptr) {
        throw std::runtime_error("IL2CPP method parameter reflection type is unavailable");
    }
    return result;
}

Object* Runtime::Call(Object* object, std::string_view method, std::span<void*> args) const {
    return Call(object, FindMethod(GetObjectClass(object), method, args.size()), args);
}

Object* Runtime::Call(Object* object, const Method* method, std::span<void*> args) const {
    auto& api = GetApi();
    if (method == nullptr) {
        throw std::runtime_error("IL2CPP method is null");
    }
    const auto operation = [this, &api, method] {
        return ClassName(api.method_get_class(method)) + "." + api.method_get_name(method);
    };
    const auto flags = api.method_get_flags(method, nullptr);
    if (api.method_get_param_count(method) != args.size() ||
        ((flags & kStatic) != 0) != (object == nullptr) ||
        (api.method_is_generic(method) && !api.method_is_inflated(method))) {
        throw std::runtime_error("IL2CPP invocation arguments or instance mismatch: " + operation());
    }
    if (object != nullptr) {
        if (!api.class_is_assignable_from(api.method_get_class(method), GetObjectClass(object))) {
            throw std::runtime_error("IL2CPP receiver type mismatch: " + operation());
        }
        if ((flags & kVirtual) != 0) {
            method = api.object_get_virtual_method(object, method);
            if (method == nullptr) {
                throw std::runtime_error("IL2CPP virtual implementation unavailable: " + operation());
            }
        }
    }
    void* instance = object;
    if (object != nullptr && api.class_is_valuetype(api.method_get_class(method))) {
        instance = api.object_unbox(object);
    }
    Object* exception = nullptr;
    Object* result = api.runtime_invoke(method, instance, args.data(), &exception);
    if (exception != nullptr) {
        ThrowManaged(operation(), exception);
    }
    return result;
}

Object* Runtime::CallStatic(Class* type, std::string_view method, std::span<void*> args) const {
    return Call(nullptr, FindMethod(type, method, args.size(), true), args);
}

Object* Runtime::CallStatic(std::string_view namesp, std::string_view type, std::string_view method,
                            std::span<void*> args, std::string_view image) const {
    return CallStatic(FindClass(namesp, type, image), method, args);
}

void Runtime::CheckField(Field* field, bool is_static, std::size_t size) const {
    auto& api = GetApi();
    const auto label = [this, &api, field] {
        return ClassName(api.field_get_parent(field)) + "." + api.field_get_name(field);
    };
    if (((static_cast<std::uint32_t>(api.field_get_flags(field)) & kStatic) != 0) != is_static) {
        throw std::runtime_error("IL2CPP field static/instance mismatch: " + label());
    }
    Class* type = api.class_from_il2cpp_type(api.field_get_type(field));
    if (type == nullptr) {
        throw std::runtime_error("IL2CPP field type unavailable: " + label());
    }
    const std::size_t expected = api.class_is_valuetype(type) ? ValueSize(type) : sizeof(Object*);
    if (size != expected) {
        throw std::runtime_error("IL2CPP field size mismatch: " + label() + " expected=" +
                                 std::to_string(expected) + " supplied=" + std::to_string(size));
    }
}

Field* Runtime::CheckedInstanceField(Object* object, std::string_view name, std::size_t size) const {
    auto& api = GetApi();
    auto* receiver = GetObjectClass(object);
    const auto hash = (reinterpret_cast<std::uintptr_t>(receiver) >> 5) ^ name.size() ^
                      (name.empty() ? 0u : static_cast<unsigned char>(name.back()) * 11u);
    auto& bucket = api.reads[hash % api.reads.size()];
    std::size_t slot = 0;
    while (slot + 1 < bucket.size()) {
        const auto& item = bucket[slot];
        if (!item.receiver || (item.receiver == receiver && item.size == size && item.name == name)) break;
        ++slot;
    }
    auto& entry = bucket[slot];
    if (entry.receiver != receiver || entry.size != size || entry.name != name) {
        auto* field = FindField(receiver, name);
        CheckField(field, false, size);
        entry = {receiver, field, std::string(name), size};
    }
    return entry.field;
}

void Runtime::GetField(Object* object, std::string_view name, void* value, std::size_t size) const {
    if (value == nullptr)
        throw std::runtime_error("IL2CPP GetField destination is null: " + Identifier(name));
    GetApi().field_get_value(object, CheckedInstanceField(object, name, size), value);
}

Object* Runtime::GetFieldValue(Object* object, std::string_view name) const {
    auto& api = GetApi();
    auto* field = FindField(GetObjectClass(object), name);
    if ((api.field_get_flags(field) & kStatic) != 0) {
        throw std::runtime_error("IL2CPP GetFieldValue expects an instance field");
    }
    return api.field_get_value_object(field, object);
}

std::vector<Runtime::InstanceField> Runtime::InstanceFields(Class* type) const {
    auto& api = GetApi();
    std::vector<InstanceField> fields;
    for (auto* current = type; current; current = api.class_get_parent(current)) {
        void* iterator = nullptr;
        while (auto* field = api.class_get_fields(current, &iterator)) {
            if ((api.field_get_flags(field) & kStatic) == 0) {
                auto* field_type = api.class_from_il2cpp_type(api.field_get_type(field));
                if (field_type) fields.push_back({api.field_get_name(field), field_type, field});
            }
        }
    }
    return fields;
}

Object* Runtime::GetFieldValue(Object* object, const InstanceField& field) const {
    auto& api = GetApi();
    if (!field.field || !IsInstance(object, api.field_get_parent(field.field)) ||
        (api.field_get_flags(field.field) & kStatic) != 0) {
        throw std::runtime_error("IL2CPP instance field does not match its receiver");
    }
    return api.field_get_value_object(field.field, object);
}

void* Runtime::FieldWriteArgument(Field* field, const void* buffer) const {
    auto& api = GetApi();
    const Type* type = api.field_get_type(field);
    // 当前原件的引用 setter 直接保存 Object*；值类型和原生指针仍从缓冲区复制。
    // 上层统一使用字段存储缓冲区，只在公开 C API 边界转换引用参数。
    bool reference = false;
    switch (api.type_get_type(type)) {
    case 0x0e:  // STRING
    case 0x12:  // CLASS
    case 0x14:  // ARRAY
    case 0x1c:  // OBJECT
    case 0x1d:  // SZARRAY
        reference = true;
        break;
    case 0x15:  // GENERICINST
        reference = !api.class_is_valuetype(api.class_from_il2cpp_type(type));
        break;
    default:
        break;
    }
    if (reference) {
        Object* object = nullptr;
        std::memcpy(&object, buffer, sizeof(object));
        return object;
    }
    return const_cast<void*>(buffer);
}

void Runtime::SetField(Object* object, std::string_view name, const void* value, std::size_t size) const {
    auto& api = GetApi();
    Field* field = CheckedInstanceField(object, name, size);
    if (value == nullptr) {
        throw std::runtime_error("IL2CPP SetField source is null: " + Identifier(name));
    }
    api.field_set_value(object, field, FieldWriteArgument(field, value));
}

std::uint32_t Runtime::ScreenFrame() const {
    auto& api = GetApi();
    if (!api.screen_frame) {
        auto* type = FindClass("Torappu.Battle", "BattleController");
        constexpr auto name = "s_fixedFrameCnt";
        auto* field = FindField(type, name);
        if (api.field_get_parent(field) != type ||
            FieldClass(type, name) != FindClass("System", "UInt32", "mscorlib"))
            throw std::runtime_error("Unexpected BattleController screen clock type");
        CheckField(field, true, sizeof(std::uint32_t));
        Initialize(type);
        api.screen_frame = field;
    }
    std::uint32_t current = 0;
    api.field_static_get_value(api.screen_frame, &current);
    return current;
}

void Runtime::Initialize(Class* type) const {
    auto& api = GetApi();
    // 用正常托管入口执行一次性类型初始化，以 runtime_invoke 捕获原版异常。
    Object* reflection_type = api.type_get_object(api.class_get_type(type));
    Object* handle = Call(reflection_type, "get_TypeHandle");
    std::array<void*, 1> args{Unbox(handle)};
    Call(nullptr, FindBoundMethod(native::MethodId::RunClassConstructor), args);
}

void Runtime::GetStaticField(Class* type, std::string_view name, void* value, std::size_t size) const {
    auto& api = GetApi();
    Field* field = FindField(type, name);
    CheckField(field, true, size);
    if (value == nullptr) {
        throw std::runtime_error("IL2CPP GetStaticField destination is null: " + Identifier(name));
    }
    Initialize(api.field_get_parent(field));
    api.field_static_get_value(field, value);
}

void Runtime::SetStaticField(Class* type, std::string_view name, const void* value, std::size_t size) const {
    auto& api = GetApi();
    Field* field = FindField(type, name);
    CheckField(field, true, size);
    if ((static_cast<std::uint32_t>(api.field_get_flags(field)) & kLiteral) != 0 || value == nullptr) {
        throw std::runtime_error("IL2CPP cannot write a literal field or null source: " + Identifier(name));
    }
    Initialize(api.field_get_parent(field));
    api.field_static_set_value(field, FieldWriteArgument(field, value));
}

Object* Runtime::NewString(std::string_view utf8) const {
    auto& api = GetApi();
    if (utf8.size() > std::numeric_limits<std::uint32_t>::max()) {
        throw std::runtime_error("IL2CPP string is too long");
    }
    Object* result = api.string_new_len(utf8.empty() ? "" : utf8.data(), static_cast<std::uint32_t>(utf8.size()));
    if (result == nullptr) {
        throw std::runtime_error("IL2CPP string allocation failed");
    }
    return result;
}

std::string Runtime::ReadString(Object* value) const {
    auto& api = GetApi();
    if (!api.string_class) api.string_class = FindClass("System", "String", "mscorlib");
    if (GetObjectClass(value) != api.string_class) {
        throw std::runtime_error("IL2CPP string read requires System.String");
    }
    const auto length = api.string_length(value);
    if (length < 0) throw std::runtime_error("IL2CPP string length is invalid");
    if (length == 0) return {};
    const auto* chars = api.string_chars(value);
    // Most sampled skill and unit IDs are small ASCII strings. Preserve NULs
    // and use the existing strict UTF-16 conversion for everything else.
    if (length <= 64) {
        char ascii[64];
        int i = 0;
        for (; i < length && static_cast<unsigned>(chars[i]) <= 0x7f; ++i)
            ascii[i] = static_cast<char>(chars[i]);
        if (i == length) return {ascii, static_cast<std::size_t>(length)};
    }
    const int count = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, chars, length,
                                         nullptr, 0, nullptr, nullptr);
    if (count == 0) throw std::runtime_error("IL2CPP string is not valid UTF-16");
    std::string result(static_cast<std::size_t>(count), '\0');
    if (WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, chars, length,
                            result.data(), count, nullptr, nullptr) != count) {
        throw std::runtime_error("IL2CPP string UTF-8 conversion failed");
    }
    return result;
}

std::string Runtime::ReadStringThreadSafe(Object* value, std::size_t max_chars) const noexcept {
    try {
        if (!api_ || value == nullptr || api_->string_length == nullptr || api_->string_chars == nullptr) {
            return {};
        }
        const auto length = api_->string_length(value);
        if (length <= 0 || max_chars == 0) {
            return {};
        }
        const auto* chars = api_->string_chars(value);
        if (chars == nullptr) {
            return {};
        }
        const auto clamped = static_cast<int>(
            (std::min)(static_cast<std::size_t>(length),
                       (std::min)(max_chars, static_cast<std::size_t>(std::numeric_limits<int>::max()))));
        const int count = WideCharToMultiByte(CP_UTF8, 0, chars, clamped, nullptr, 0, nullptr, nullptr);
        if (count <= 0) {
            return {};
        }
        std::string result(static_cast<std::size_t>(count), '\0');
        if (WideCharToMultiByte(CP_UTF8, 0, chars, clamped, result.data(), count, nullptr, nullptr) != count) {
            return {};
        }
        return result;
    } catch (...) {
        return {};
    }
}

Object* Runtime::NewArray(Class* element, std::size_t length) const {
    auto& api = GetApi();
    if (element == nullptr || length > static_cast<std::size_t>(std::numeric_limits<std::int32_t>::max())) {
        throw std::runtime_error("IL2CPP array element or length is invalid");
    }
    Object* result = api.array_new(element, length);
    if (result == nullptr) {
        throw std::runtime_error("IL2CPP array allocation failed: " + ClassName(element));
    }
    return result;
}

void Runtime::ArraySetValue(Object* array, std::size_t index, Object* value) const {
    auto& api = GetApi();
    Class* type = GetObjectClass(array);
    if (api.class_get_rank(type) != 1) {
        throw std::runtime_error("IL2CPP ArraySetValue requires a one-dimensional array");
    }
    if (index >= api.array_length(array) ||
        index > static_cast<std::size_t>(std::numeric_limits<std::int32_t>::max())) {
        throw std::runtime_error("IL2CPP array index is out of range");
    }
    Class* array_type = FindClass("System", "Array", "mscorlib");
    Class* object_type = FindClass("System", "Object", "mscorlib");
    Class* int_type = FindClass("System", "Int32", "mscorlib");
    const Method* selected = nullptr;
    void* iterator = nullptr;
    while (const Method* method = api.class_get_methods(array_type, &iterator)) {
        if (std::string_view(api.method_get_name(method)) == "SetValue" && api.method_get_param_count(method) == 2 &&
            api.class_from_il2cpp_type(api.method_get_param(method, 0)) == object_type &&
            api.class_from_il2cpp_type(api.method_get_param(method, 1)) == int_type) {
            selected = method;
            break;
        }
    }
    if (selected == nullptr) {
        throw std::runtime_error("IL2CPP System.Array.SetValue(Object, Int32) is unavailable");
    }
    auto position = static_cast<std::int32_t>(index);
    std::array<void*, 2> args{value, &position};
    Call(array, selected, args);
}

Object* Runtime::ArrayGetValue(Object* array, std::size_t index) const {
    auto& api = GetApi();
    if (api.class_get_rank(GetObjectClass(array)) != 1 || index >= api.array_length(array) ||
        index > static_cast<std::size_t>(std::numeric_limits<std::int32_t>::max())) {
        throw std::runtime_error("IL2CPP ArrayGetValue requires a valid one-dimensional array index");
    }
    if (!api.array_get_value_int32) {
        auto* type = FindClass("System", "Array", "mscorlib");
        auto* int_type = FindClass("System", "Int32", "mscorlib");
        void* iterator = nullptr;
        while (const Method* method = api.class_get_methods(type, &iterator)) {
            if (std::string_view(api.method_get_name(method)) == "GetValue" &&
                api.method_get_param_count(method) == 1 &&
                api.class_from_il2cpp_type(api.method_get_param(method, 0)) == int_type) {
                api.array_get_value_int32 = method;
                break;
            }
        }
        if (!api.array_get_value_int32) {
            throw std::runtime_error("IL2CPP System.Array.GetValue(Int32) is unavailable");
        }
    }
    auto position = static_cast<std::int32_t>(index);
    std::array<void*, 1> arguments{&position};
    return Call(array, api.array_get_value_int32, arguments);
}

void* Runtime::Unbox(Object* object) const {
    auto& api = GetApi();
    if (!api.class_is_valuetype(GetObjectClass(object))) {
        throw std::runtime_error("IL2CPP Unbox requires a boxed value type");
    }
    void* result = api.object_unbox(object);
    if (result == nullptr) {
        throw std::runtime_error("IL2CPP unboxed payload is null");
    }
    return result;
}

void* Runtime::ResolveICall(std::string_view name) const {
    auto& api = GetApi();
    const auto call_name = Identifier(name);
    const ICall result = api.resolve_icall(call_name.c_str());
    if (result == nullptr) {
        throw std::runtime_error("IL2CPP internal call not found: " + call_name);
    }
    return std::bit_cast<void*>(result);
}

RootHandle Runtime::Root(Object* object) const {
    auto& api = GetApi();
    if (object == nullptr) {
        throw std::runtime_error("IL2CPP cannot root a null object");
    }
    const RootHandle handle = api.gchandle_new(object, false);
    if (handle == 0) {
        throw std::runtime_error("IL2CPP root allocation failed");
    }
    return handle;
}

Object* Runtime::GetRoot(RootHandle handle) const {
    auto& api = GetApi();
    Object* object = handle != 0 ? api.gchandle_get_target(handle) : nullptr;
    if (object == nullptr) {
        throw std::runtime_error("IL2CPP root handle has no target");
    }
    return object;
}

void Runtime::Unroot(RootHandle handle) const {
    auto& api = GetApi();
    if (handle == 0) {
        throw std::runtime_error("IL2CPP root handle is invalid");
    }
    api.gchandle_free(handle);
}

void Runtime::ThrowManaged(std::string_view operation, Object* exception) const {
    auto& api = GetApi();
    std::array<char, 8192> message{};
    std::array<char, 8192> trace{};
    api.format_exception(exception, message.data(), static_cast<int>(message.size()));
    api.format_stack_trace(exception, trace.data(), static_cast<int>(trace.size()));
    message.back() = '\0';
    trace.back() = '\0';
    throw std::runtime_error("IL2CPP managed exception in " + std::string(operation) + ": " +
                             ClassName(GetObjectClass(exception)) + ": " + message.data() + "\n" + trace.data());
}

}  // namespace ark::il2cpp

#include "managed_frame.inl"
