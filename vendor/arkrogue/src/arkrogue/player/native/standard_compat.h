#pragma once

#include "il2cpp.h"

namespace ark {

// 仅限已固定的标准 UnityPlayer 与原版 GameAssembly，在最早的 Unity 主线程回调安装。
// 必须早于文字/相机的首次内部调用；整个 Player 只使用一个 IL2CPP domain。
// 保留标准对象及常规渲染；不实现原版标点规则、额外深度复制或可缩放目标画面。
void InstallStandardCompatibility(il2cpp::Runtime& runtime, HMODULE unity, HANDLE log);

}  // namespace ark
