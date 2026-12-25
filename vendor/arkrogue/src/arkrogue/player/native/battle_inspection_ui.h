#pragma once
#include "battle_inspection.h"
#include <array>
#include <optional>

namespace ark {
class BattleStartup;
class BattleInspectionUi {
public:
    bool Open(il2cpp::Runtime&, BattleStartup&);
    void Show(il2cpp::Runtime&, BattleStartup&, const BattleInspection::View&);
    void Show(il2cpp::Runtime&, BattleStartup&, std::string_view);
    bool Opened() const { return open_; }
    bool InspectingUnits() const { return units_; }
    std::optional<std::array<float, 2>> TakeSelection();
    void RevealSelection(il2cpp::Runtime&, bool selected);
    void Reset(il2cpp::Runtime&);
    bool Input(HWND, UINT, WPARAM, LPARAM, const BattleInspection&, bool can_pick);
private:
    il2cpp::RootHandle root_ = 0, panel_ = 0, text_ = 0, title_ = 0, scroll_ = 0, units_title_ = 0, prompt_ = 0;
    struct RowSlot {
        il2cpp::RootHandle background = 0, text = 0, icon = 0, height = 0;
        std::array<il2cpp::RootHandle, 3> columns{};
    };
    std::vector<RowSlot> rows_;
    std::vector<BattleInspection::Row> displayed_rows_;
    std::string displayed_;
    std::optional<std::array<float, 2>> selection_;
    bool attempted_ = false, open_ = false, panel_visible_ = false, units_ = false, panel_on_left_ = false;
    bool pressed_ = false;
    enum class Button { None, Waves, Units, Target, Panel, Collapse, Side };
    Button button_pressed_ = Button::None, button_pending_ = Button::None;
    int scroll_delta_ = 0;
    void SetPanelVisible(il2cpp::Runtime&, bool);
    void PlacePanel(il2cpp::Runtime&);
    void GrowRows(il2cpp::Runtime&, BattleStartup&, std::size_t count);
};
}  // namespace ark
