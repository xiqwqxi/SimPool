#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <cstddef>
#include <cstdint>
#include <memory>
#include <span>
#include <string>
#include <string_view>
#include <type_traits>
#include <vector>

namespace ark::native {
enum class MethodId : std::size_t;
enum class HookId : std::size_t;
}

namespace ark::il2cpp {

struct Class;
struct Object;
struct Method;
struct Field;
using RootHandle = std::uint32_t;

bool IsExecutableImageAddress(HMODULE module, const void* address);

// 模块和 IL2CPP domain 必须比 Runtime 及其对象活得更久。
// 除 Bind 外，所有操作仅限调用者已从 Unity 回调进入的同一主线程。
class Runtime final {
public:
    Runtime();
    ~Runtime();
    Runtime(const Runtime&) = delete;
    Runtime& operator=(const Runtime&) = delete;

    void Bind(HMODULE module);
    // 只附加当前线程；该函数本身不能证明当前线程是 Unity 主线程。
    void AttachCurrentUnityThread();

    Class* FindClass(std::string_view namesp, std::string_view type,
                     std::string_view image = "Assembly-CSharp") const;
    Class* GetObjectClass(Object* object) const;
    bool IsInstance(Object* object, Class* type) const;
    bool IsAssignable(Class* base, Class* type) const;
    std::string ClassName(Class* type) const;
    Class* ArrayElementClass(Class* type) const;
    std::size_t ArrayLength(Object* array) const;
    Class* FieldClass(Class* type, std::string_view field) const;
    std::uint32_t ScreenFrame() const;
    std::size_t ValueSize(Class* type) const;
    Object* New(Class* type, bool construct = true) const;
    // Nullable 不能经 object_new 保留包装类型。由原版构造函数生成完整字段值。
    // boxed_value 及其引用在缓冲使用完之前必须由调用者持根。
    std::vector<std::byte> ConstructNullableValue(Class* nullable_type, Object* boxed_value) const;

    // 只查找已闭合的方法；同名同参数数量的多个重载会明确报错。
    const Method* FindMethod(Class* type, std::string_view name, std::size_t argc,
                             bool is_static = false) const;
    const Method* FindBoundMethod(native::MethodId binding) const;
    // Synchronous getter on the unboxed Modifier& passed to Entity.ApplyModifier.
    Object* ReadModifier(void* modifier, native::MethodId getter) const;
    std::uintptr_t BoundHookAddress(native::HookId binding) const;
    const void* ValueReader(Object* receiver, const Method*& method, std::string_view expected,
                            std::size_t size) const;
    const void* ReferenceReader(Object* receiver, const Method*& method,
                                std::string_view expected) const;
    const void* PoseReader(Object* receiver, native::MethodId binding) const;
    void ResolveNativeBindings() const;
    Class* ParameterClass(const Method* method, std::uint32_t index) const;
    // 返回方法参数的真实 System.Type，供原版反射入口绑定闭合委托。
    Object* ParameterType(const Method* method, std::uint32_t index) const;
    // args 中引用参数直接放 Object*，值类型参数放值的地址；by-ref 参数放变量地址。
    // 返回值为原版装箱对象。void 返回和合法 null 都返回 nullptr。
    Object* Call(Object* object, std::string_view method,
                 std::span<void*> args = {}) const;
    Object* Call(Object* object, const Method* method,
                 std::span<void*> args = {}) const;
    Object* CallStatic(Class* type, std::string_view method,
                       std::span<void*> args = {}) const;
    Object* CallStatic(std::string_view namesp, std::string_view type,
                       std::string_view method, std::span<void*> args = {},
                       std::string_view image = "Assembly-CSharp") const;

    // 字段沿基类查找。size 必须等于实际字段存储大小；引用字段传 Object* 的地址。
    void GetField(Object* object, std::string_view name, void* value,
                  std::size_t size) const;
    // 原版 API 返回引用或装箱字段，避免调用者复制含托管引用的结构体。
    Object* GetFieldValue(Object* object, std::string_view name) const;
    struct InstanceField {
        std::string_view name;
        Class* type;
        Field* field;
    };
    std::vector<InstanceField> InstanceFields(Class* type) const;
    Object* GetFieldValue(Object* object, const InstanceField& field) const;
    void SetField(Object* object, std::string_view name, const void* value,
                  std::size_t size) const;
    void GetStaticField(Class* type, std::string_view name, void* value,
                        std::size_t size) const;
    void SetStaticField(Class* type, std::string_view name, const void* value,
                        std::size_t size) const;

    template <typename T>
    T GetField(Object* object, std::string_view name) const {
        static_assert(std::is_trivially_copyable_v<T>);
        T value{};
        GetField(object, name, &value, sizeof(value));
        return value;
    }
    template <typename T>
    void SetField(Object* object, std::string_view name, const T& value) const {
        static_assert(std::is_trivially_copyable_v<T>);
        SetField(object, name, &value, sizeof(value));
    }
    template <typename T>
    T GetStaticField(Class* type, std::string_view name) const {
        static_assert(std::is_trivially_copyable_v<T>);
        T value{};
        GetStaticField(type, name, &value, sizeof(value));
        return value;
    }
    template <typename T>
    void SetStaticField(Class* type, std::string_view name, const T& value) const {
        static_assert(std::is_trivially_copyable_v<T>);
        SetStaticField(type, name, &value, sizeof(value));
    }

    Object* NewString(std::string_view utf8) const;
    std::string ReadString(Object* value) const;
    // 仅供诊断回调在任意 Unity 线程安全读取托管字符串，不访问托管类型系统，不抛异常。
    std::string ReadStringThreadSafe(Object* value, std::size_t max_chars = 512) const noexcept;
    Object* NewArray(Class* element, std::size_t length) const;
    // 通过 System.Array.SetValue 写入引用或装箱值，由原版检查类型并处理写屏障。
    void ArraySetValue(Object* array, std::size_t index, Object* value) const;
    Object* ArrayGetValue(Object* array, std::size_t index) const;
    void* Unbox(Object* object) const;
    void* ResolveICall(std::string_view name) const;

    // 跨 Unity 回调保存对象时显式持有根；调用者在 domain 关闭前配对释放。
    RootHandle Root(Object* object) const;
    Object* GetRoot(RootHandle handle) const;
    void Unroot(RootHandle handle) const;

private:
    friend class ManagedFrame;
    struct Api;
    std::unique_ptr<Api> api_;
    DWORD owner_thread_ = 0;

    Api& GetApi() const;
    const void* PropertyReader(Object* receiver, const Method*& method,
                               std::string_view expected, std::size_t size, bool reference) const;
    Field* FindField(Class* type, std::string_view name) const;
    Field* CheckedInstanceField(Object* object, std::string_view name, std::size_t size) const;
    void CheckField(Field* field, bool is_static, std::size_t size) const;
    void* FieldWriteArgument(Field* field, const void* buffer) const;
    void Initialize(Class* type) const;
    [[noreturn]] void ThrowManaged(std::string_view operation, Object* exception) const;
};

// Independent Player only. A same-session managed state experiment. No
// handles or object identities may cross session/domain boundaries.
class ManagedFrame final {
public:
    ManagedFrame();
    ~ManagedFrame();
    std::string Capture(Runtime& runtime, Object* controller);
    std::string Restore(Runtime& runtime, Object* controller);
    void Release(Runtime& runtime);
private:
    struct State;
    std::unique_ptr<State> state_;
};

}  // namespace ark::il2cpp
