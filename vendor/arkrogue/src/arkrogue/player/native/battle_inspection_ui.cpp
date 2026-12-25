#include "battle_inspection_ui.h"
#include "battle.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <windowsx.h>

namespace ark {
namespace {
// Canvas 只负责显示，观察输入由窗口过程在 Unity 更新前处理。
constexpr std::string_view kCreatePanel = R"lua(
local U, UI = CS.UnityEngine, CS.UnityEngine.UI
local v = U.Vector2
local function node(name, parent)
    local go = U.GameObject(name, typeof(U.RectTransform))
    if parent then go.transform:SetParent(parent.transform, false) end
    return go
end
local function bounds(go, lo, hi, a, b)
    local t = go.transform
    t.anchorMin, t.anchorMax, t.offsetMin, t.offsetMax = lo, hi, a, b
end
local function text(name, parent, value)
    local go = node(name, parent)
    local label = go:AddComponent(typeof(UI.Text))
    label.fontSize, label.color, label.raycastTarget = 18, U.Color.white, false
    label.supportRichText, label.text = true, value
    return go, label
end
local root = node("ArkRogue 战斗观察")
root:SetActive(false)
local ok, result = pcall(function()
    local canvas = root:AddComponent(typeof(U.Canvas))
    canvas.renderMode, canvas.sortingOrder = U.RenderMode.ScreenSpaceOverlay, 100
    local scaler = root:AddComponent(typeof(UI.CanvasScaler))
    scaler.uiScaleMode = UI.CanvasScaler.ScaleMode.ScaleWithScreenSize
    scaler.referenceResolution, scaler.matchWidthOrHeight = v(1280, 720), 0
    local function button(name, parent, left, right, top, bottom)
        local control = node(name, parent)
        bounds(control, v(1, 1), v(1, 1), v(left, bottom), v(right, top))
        local image = control:AddComponent(typeof(UI.Image))
        image.color, image.raycastTarget = U.Color(0.10, 0.17, 0.15, 0.96), false
        local caption, label = text("标题", control, name)
        bounds(caption, v(0, 0), v(1, 1), v(0, 0), v(0, 0))
        label.alignment = U.TextAnchor.MiddleCenter
        return label
    end
    local waves = button("波次", root, -126, -16, -104, -142)
    local units = button("查看单位", root, -248, -134, -104, -142)
    local panel = node("战斗观察侧栏", root)
    bounds(panel, v(1, 0), v(1, 1), v(-442, 134), v(-16, -151))
    local image = panel:AddComponent(typeof(UI.Image))
    image.color, image.raycastTarget = U.Color(0.07, 0.11, 0.10, 0.96), false
    local collapse = button("收起", panel, -76, -8, -4, -36)
    local side = button("换边", panel, -150, -82, -4, -36)
    local scrollGo = node("滚动区域", panel)
    bounds(scrollGo, v(0, 0), v(1, 1), v(10, 10), v(-10, -42))
    local scroll = scrollGo:AddComponent(typeof(UI.ScrollRect))
    scroll.horizontal, scroll.movementType = false, UI.ScrollRect.MovementType.Clamped
    local viewport = node("裁剪区域", scrollGo)
    bounds(viewport, v(0, 0), v(1, 1), v(0, 0), v(0, 0))
    viewport:AddComponent(typeof(UI.RectMask2D))
    local content = node("内容", viewport)
    bounds(content, v(0, 1), v(1, 1), v(0, 0), v(0, 0))
    content.transform.pivot = v(0, 1)
    local layout = content:AddComponent(typeof(UI.VerticalLayoutGroup))
    layout.spacing, layout.childControlWidth, layout.childControlHeight = 4, true, true
    layout.childForceExpandWidth, layout.childForceExpandHeight = true, false
    local _, body = text("标题和说明", content, "")
    content:AddComponent(typeof(UI.ContentSizeFitter)).verticalFit = UI.ContentSizeFitter.FitMode.PreferredSize
    scroll.viewport, scroll.content = viewport.transform, content.transform
    panel:SetActive(false)
    local prompt, promptText = text("点选提示", root, "点击场上的敌人或我方单位")
    bounds(prompt, v(1, 1), v(1, 1), v(-440, -183), v(-16, -151))
    promptText.alignment, promptText.fontSize = U.TextAnchor.MiddleRight, 17
    prompt:SetActive(false)
    return {root, panel, body, waves, scroll, units, promptText, collapse, side}
end)
if not ok then U.Object.Destroy(root); error(result) end
return table.unpack(result)
)lua";

constexpr std::string_view kCreateRows = R"lua(
local U, UI = CS.UnityEngine, CS.UnityEngine.UI
local v = U.Vector2
local root = U.GameObject.Find("ArkRogue 战斗观察")
local content = root.transform:Find("战斗观察侧栏/滚动区域/裁剪区域/内容")
local result = {}
local function text(parent)
    local go = U.GameObject("文字", typeof(U.RectTransform))
    go.transform:SetParent(parent.transform, false)
    local label = go:AddComponent(typeof(UI.Text))
    label.fontSize, label.color, label.raycastTarget = 18, U.Color.white, false
    label.supportRichText, label.alignment = true, U.TextAnchor.MiddleLeft
    return label
end
for i = 1, COUNT do
    local row = U.GameObject("详情行", typeof(U.RectTransform))
    row.transform:SetParent(content, false)
    local background = row:AddComponent(typeof(UI.Image))
    background.color, background.raycastTarget = U.Color(0.13, 0.21, 0.18, 0.96), false
    local height = row:AddComponent(typeof(UI.LayoutElement))
    local caption = text(row)
    local iconGo = U.GameObject("敌人图标", typeof(U.RectTransform))
    iconGo.transform:SetParent(row.transform, false)
    local t = iconGo.transform
    t.anchorMin, t.anchorMax, t.offsetMin, t.offsetMax = v(0, 0.5), v(0, 0.5), v(4, -16), v(36, 16)
    local icon = iconGo:AddComponent(typeof(UI.Image))
    icon.raycastTarget, icon.preserveAspect = false, true
    result[#result + 1], result[#result + 2] = background, caption
    result[#result + 1], result[#result + 2] = icon, height
    for j = 1, 3 do result[#result + 1] = text(row) end
    row:SetActive(false)
end
return table.unpack(result)
)lua";

void Active(il2cpp::Runtime& runtime, il2cpp::Object* component, bool visible) {
    std::array<void*, 1> args{&visible};
    runtime.Call(runtime.Call(component, "get_gameObject"), "SetActive", args);
}
template <std::size_t N>
void Vector(il2cpp::Runtime& runtime, il2cpp::Object* object, std::string_view setter, std::array<float, N> value) {
    std::array<void*, 1> args{value.data()};
    runtime.Call(object, setter, args);
}
void Text(il2cpp::Runtime& runtime, il2cpp::RootHandle object, std::string_view value) {
    std::array<void*, 1> args{runtime.NewString(value)};
    runtime.Call(runtime.GetRoot(object), "set_text", args);
}
void Cell(il2cpp::Runtime& runtime, il2cpp::Object* label, float left, float right, int alignment) {
    auto* rect = runtime.Call(label, "get_rectTransform");
    Vector(runtime, rect, "set_anchorMin", std::array{left, 0.0f});
    Vector(runtime, rect, "set_anchorMax", std::array{right, 1.0f});
    Vector(runtime, rect, "set_offsetMin", std::array{4.0f, 2.0f});
    Vector(runtime, rect, "set_offsetMax", std::array{-4.0f, -2.0f});
    std::array<void*, 1> args{&alignment};
    runtime.Call(label, "set_alignment", args);
}
}  // namespace

bool BattleInspectionUi::Open(il2cpp::Runtime& runtime, BattleStartup& battle) {
    if (!root_) {
        if (attempted_) return false;
        attempted_ = true;
        const auto result = runtime.Root(battle.CreateInspectionUi(kCreatePanel));
        try {
            const auto handle = [&](std::size_t i) { return runtime.Root(runtime.ArrayGetValue(runtime.GetRoot(result), i)); };
            root_ = handle(0); panel_ = handle(1); text_ = handle(2); title_ = handle(3);
            scroll_ = handle(4); units_title_ = handle(5); prompt_ = handle(6);
            std::array<void*, 1> font{battle.InspectionFont()};
            for (auto object : {text_, title_, units_title_, prompt_}) runtime.Call(runtime.GetRoot(object), "set_font", font);
            for (std::size_t i : {7u, 8u}) {
                runtime.Call(runtime.ArrayGetValue(runtime.GetRoot(result), i), "set_font", font);
            }
            bool visible = true;
            std::array<void*, 1> args{&visible};
            runtime.Call(runtime.GetRoot(root_), "SetActive", args);
        } catch (...) { runtime.Unroot(result); Reset(runtime); throw; }
        runtime.Unroot(result);
    }
    const auto button = std::exchange(button_pending_, Button::None);
    if (button == Button::Waves || button == Button::Units) {
        const bool units = button == Button::Units;
        open_ = !(open_ && units == units_);
        units_ = open_ && units;
        SetPanelVisible(runtime, open_ && !units_);
        Text(runtime, title_, open_ && !units_ ? "收起波次" : "波次");
        Text(runtime, units_title_, units_ ? "结束查看" : "查看单位");
    } else if (button == Button::Collapse) {
        SetPanelVisible(runtime, false);
        if (!units_) { open_ = false; Text(runtime, title_, "波次"); }
    } else if (button == Button::Side) {
        panel_on_left_ = !panel_on_left_;
        PlacePanel(runtime);
    }
    Active(runtime, runtime.GetRoot(prompt_), units_ && !panel_visible_);
    if (panel_visible_ && scroll_delta_) {
        auto* scroll = runtime.GetRoot(scroll_);
        const float current = *static_cast<const float*>(runtime.Unbox(runtime.Call(scroll, "get_verticalNormalizedPosition")));
        float position = std::clamp(current + static_cast<float>(scroll_delta_) / 1200.0f, 0.0f, 1.0f);
        std::array<void*, 1> args{&position};
        runtime.Call(scroll, "set_verticalNormalizedPosition", args);
    }
    scroll_delta_ = 0;
    return open_;
}

void BattleInspectionUi::SetPanelVisible(il2cpp::Runtime& runtime, bool visible) {
    if (visible == panel_visible_) return;
    panel_visible_ = visible;
    Active(runtime, runtime.GetRoot(panel_), visible);
    if (visible) {
        float top = 1;
        std::array<void*, 1> args{&top};
        runtime.Call(runtime.GetRoot(scroll_), "set_verticalNormalizedPosition", args);
    }
}

void BattleInspectionUi::RevealSelection(il2cpp::Runtime& runtime, bool selected) {
    SetPanelVisible(runtime, selected);
    if (selected) {
        float top = 1;
        std::array<void*, 1> args{&top};
        runtime.Call(runtime.GetRoot(scroll_), "set_verticalNormalizedPosition", args);
    }
    Active(runtime, runtime.GetRoot(prompt_), units_ && !selected);
}

bool BattleInspectionUi::Input(HWND parent, UINT message, WPARAM wparam, LPARAM lparam,
                               const BattleInspection& inspection, bool can_pick) {
    if (!root_ || (message != WM_LBUTTONDOWN && message != WM_LBUTTONUP && message != WM_MOUSEWHEEL)) return false;
    RECT client{};
    if (!GetClientRect(parent, &client) || client.right <= 0 || client.bottom <= 0) return false;
    POINT point{GET_X_LPARAM(lparam), GET_Y_LPARAM(lparam)};
    if (message == WM_MOUSEWHEEL && !ScreenToClient(parent, &point)) return false;
    const auto px = [&](int units) { return MulDiv(units, client.right, 1280); };
    const int left = panel_on_left_ ? px(16) : client.right - px(442);
    const int right = panel_on_left_ ? px(442) : client.right - px(16);
    const RECT panel{left, px(151), right, client.bottom - px(134)};
    const RECT waves{client.right - px(126), px(104), client.right - px(16), px(142)};
    const RECT units{client.right - px(248), px(104), client.right - px(134), px(142)};
    const RECT collapse{right - px(76), px(155), right - px(8), px(187)};
    const RECT side{right - px(150), px(155), right - px(82), px(187)};
    const bool on_panel = panel_visible_ && PtInRect(&panel, point) != FALSE;
    const std::array position{static_cast<float>(point.x) / static_cast<float>(client.right), static_cast<float>(point.y) / static_cast<float>(client.bottom)};
    Button button = Button::None;
    if (PtInRect(&waves, point)) button = Button::Waves;
    else if (PtInRect(&units, point)) button = Button::Units;
    else if (on_panel && PtInRect(&collapse, point)) button = Button::Collapse;
    else if (on_panel && PtInRect(&side, point)) button = Button::Side;
    else if (on_panel) button = Button::Panel;
    else if (units_ && can_pick && inspection.Hit(position[0], position[1])) button = Button::Target;
    if (message == WM_MOUSEWHEEL) {
        if (on_panel) scroll_delta_ += GET_WHEEL_DELTA_WPARAM(wparam);
        return on_panel;
    }
    if (message == WM_LBUTTONDOWN) {
        button_pressed_ = button;
        pressed_ = button != Button::None;
        return pressed_;
    }
    if (!std::exchange(pressed_, false)) return false;
    if (button == button_pressed_) {
        if (button == Button::Target) selection_ = position;
        else if (button != Button::Panel) button_pending_ = button;
    }
    button_pressed_ = Button::None;
    return true;
}

std::optional<std::array<float, 2>> BattleInspectionUi::TakeSelection() {
    return std::exchange(selection_, std::nullopt);
}

void BattleInspectionUi::PlacePanel(il2cpp::Runtime& runtime) {
    auto* transform = runtime.Call(runtime.GetRoot(panel_), "get_transform");
    const float anchor = panel_on_left_ ? 0.0f : 1.0f;
    Vector(runtime, transform, "set_anchorMin", std::array{anchor, 0.0f});
    Vector(runtime, transform, "set_anchorMax", std::array{anchor, 1.0f});
    Vector(runtime, transform, "set_offsetMin", std::array{panel_on_left_ ? 16.0f : -442.0f, 134.0f});
    Vector(runtime, transform, "set_offsetMax", std::array{panel_on_left_ ? 442.0f : -16.0f, -151.0f});
}

void BattleInspectionUi::GrowRows(il2cpp::Runtime& runtime, BattleStartup& battle, std::size_t count) {
    if (count <= rows_.size()) return;
    auto source = std::string(kCreateRows);
    source.replace(source.find("COUNT"), 5, std::to_string(count - rows_.size()));
    const auto result = runtime.Root(battle.CreateInspectionUi(source));
    try {
        std::size_t index = 0;
        const auto next = [&] { return runtime.Root(runtime.ArrayGetValue(runtime.GetRoot(result), index++)); };
        std::array<void*, 1> font{battle.InspectionFont()};
        while (rows_.size() < count) {
            rows_.emplace_back();
            auto& row = rows_.back();
            row.background = next(); row.text = next(); row.icon = next(); row.height = next();
            runtime.Call(runtime.GetRoot(row.text), "set_font", font);
            for (auto& column : row.columns) { column = next(); runtime.Call(runtime.GetRoot(column), "set_font", font); }
        }
    } catch (...) { runtime.Unroot(result); throw; }
    runtime.Unroot(result);
}

void BattleInspectionUi::Show(il2cpp::Runtime& runtime, BattleStartup& battle, std::string_view text) {
    Show(runtime, battle, BattleInspection::View{std::string(text), {}});
}

void BattleInspectionUi::Show(il2cpp::Runtime& runtime, BattleStartup& battle, const BattleInspection::View& view) {
    if (!panel_visible_) return;
    GrowRows(runtime, battle, view.rows.size());
    if (displayed_ != view.heading) { Text(runtime, text_, view.heading); displayed_ = view.heading; }
    for (std::size_t i = 0; i < view.rows.size(); ++i) {
        const auto& row = view.rows[i];
        if (i < displayed_rows_.size() && row == displayed_rows_[i]) continue;
        const auto& slot = rows_[i];
        auto* label = runtime.GetRoot(slot.text);
        const bool table = row.table != BattleInspection::Table::None;
        Text(runtime, slot.text, row.text);
        Cell(runtime, label, 0, table ? 0.28f : 1.0f, 3);
        int size = table ? 15 : 18;
        std::array<void*, 1> args{&size};
        runtime.Call(label, "set_fontSize", args);
        bool fit = table;
        std::array<void*, 1> fit_args{&fit};
        runtime.Call(label, "set_resizeTextForBestFit", fit_args);
        int minimum = 12;
        std::array<void*, 1> min_args{&minimum};
        runtime.Call(label, "set_resizeTextMinSize", min_args);
        runtime.Call(label, "set_resizeTextMaxSize", args);
        for (std::size_t j = 0; j < slot.columns.size(); ++j) {
            auto* column = runtime.GetRoot(slot.columns[j]);
            const bool visible = table && (row.table == BattleInspection::Table::Attributes || j < 2);
            Active(runtime, column, visible);
            if (!visible) continue;
            const float width = row.table == BattleInspection::Table::Attributes ? 0.24f : 0.36f;
            Cell(runtime, column, 0.28f + static_cast<float>(j) * width, 0.28f + static_cast<float>(j + 1) * width, 5);
            Text(runtime, slot.columns[j], row.columns[j]);
            runtime.Call(column, "set_fontSize", args);
            runtime.Call(column, "set_resizeTextForBestFit", fit_args);
            runtime.Call(column, "set_resizeTextMinSize", min_args);
            runtime.Call(column, "set_resizeTextMaxSize", args);
        }
        if (i >= displayed_rows_.size() || row.enemy_id != displayed_rows_[i].enemy_id ||
            row.table != displayed_rows_[i].table) {
            auto* icon = runtime.GetRoot(slot.icon);
            il2cpp::Object* sprite = nullptr;
            if (!row.enemy_id.empty()) {
                auto* art = runtime.GetStaticField<il2cpp::Object*>(runtime.FindClass("Torappu.Battle", "ArtCollection"), "s_instance");
                std::array<void*, 1> id{runtime.NewString(row.enemy_id)};
                if (art) sprite = runtime.Call(art, "GetEnemyIcon", id);
            }
            std::array<void*, 1> sprite_args{sprite};
            runtime.Call(icon, "set_sprite", sprite_args);
            Active(runtime, icon, sprite != nullptr);
        }
        if (!row.enemy_id.empty()) {
            Vector(runtime, runtime.Call(label, "get_rectTransform"), "set_offsetMin", std::array{44.0f, 2.0f});
        }
        float height = table ? 36.0f : row.enemy_id.empty() ? 34.0f : 60.0f;
        height = std::max(height, 26.0f * (1 + static_cast<float>(std::ranges::count(row.text, '\n'))));
        args[0] = &height;
        runtime.Call(runtime.GetRoot(slot.height), "set_preferredHeight", args);
        Vector(runtime, runtime.GetRoot(slot.background), "set_color", row.heading
            ? std::array{0.18f, 0.30f, 0.26f, 1.0f} : std::array{0.13f, 0.21f, 0.18f, 0.96f});
        Active(runtime, runtime.GetRoot(slot.background), true);
    }
    for (std::size_t i = view.rows.size(); i < displayed_rows_.size(); ++i) Active(runtime, runtime.GetRoot(rows_[i].background), false);
    displayed_rows_ = view.rows;
}

void BattleInspectionUi::Reset(il2cpp::Runtime& runtime) {
    if (root_) {
        std::array<void*, 1> args{runtime.GetRoot(root_)};
        runtime.CallStatic("UnityEngine", "Object", "Destroy", args, "UnityEngine.CoreModule");
    }
    for (auto& row : rows_) {
        for (auto handle : {row.background, row.text, row.icon, row.height, row.columns[0], row.columns[1], row.columns[2]}) {
            if (handle) runtime.Unroot(handle);
        }
    }
    rows_.clear();
    for (auto* handle : {&root_, &panel_, &text_, &title_, &scroll_, &units_title_, &prompt_}) {
        if (*handle) runtime.Unroot(*handle);
        *handle = 0;
    }
    displayed_.clear(); displayed_rows_.clear(); selection_.reset();
    attempted_ = open_ = panel_visible_ = units_ = panel_on_left_ = pressed_ = false;
    button_pressed_ = button_pending_ = Button::None;
    scroll_delta_ = 0;
}
}  // namespace ark
