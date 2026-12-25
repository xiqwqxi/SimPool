import { clear, el } from "./dom.js";

function relicHintTags(relicMeta) {
  const inputs = relicMeta?.inputs || {};
  const tags = [];
  if (inputs.counter) tags.push(`可调层数·${inputs.counter}`);
  if (inputs.binding) tags.push("绑定干员增益");
  if (inputs.random_target) tags.push("可指定随机目标");
  if (inputs.zone_into_buff) tags.push("需填入区次数");
  if (inputs.inventory) tags.push("关联零件库存");
  return tags;
}

function renderRelicPickList(ui, ctx) {
  const { relicsCatalog, filterText, form, onFormChange } = ctx;
  const query = (filterText || "").trim().toLowerCase();
  const filtered = (relicsCatalog || []).filter((r) => {
    if (!query) return true;
    return `${r.name} ${r.description || ""} ${r.id}`.toLowerCase().includes(query);
  });

  clear(ui.pickList);
  if (filtered.length === 0) {
    ui.pickList.append(el("div", { className: "empty-note", text: "无匹配藏品" }));
    return;
  }
  for (const relic of filtered.slice(0, 80)) {
    const tags = relicHintTags(relic);
    ui.pickList.append(
      el(
        "button",
        {
          type: "button",
          className: "pick-item",
          title: `${relic.name} (${relic.id})${relic.description ? `\n${relic.description}` : ""}`,
          onClick: () => {
            form.relics.push({ id: relic.id, layer: "" });
            onFormChange();
          },
        },
        el("span", { className: "pick-item-title", text: `+ ${relic.name}` }),
        relic.description
          ? el("span", { className: "pick-item-desc", text: relic.description })
          : null,
        tags.length
          ? el("span", { className: "pick-item-meta", text: tags.join(" · ") })
          : null
      )
    );
  }
}

function renderSquadAndSelectedRelics(ui, ctx) {
  const { squads, relicsCatalog, form, onFormChange } = ctx;

  clear(ui.squadBox);
  const selectedSquad = (squads || []).find((s) => s.id === form.squad);
  ui.squadBox.append(
    el(
      "div",
      { className: "form-stack", style: "margin-bottom:14px;" },
      el(
        "label",
        { className: "field", dataset: { specPath: "/squad" } },
        el("span", { text: "所选分队" }),
        el(
          "select",
          {
            onChange: (e) => {
              form.squad = e.target.value || null;
              onFormChange();
            },
          },
          [
            el("option", { value: "", selected: !form.squad, text: "不携带分队" }),
            ...(squads || []).map((s) =>
              el("option", {
                value: s.id,
                selected: form.squad === s.id,
                text: s.name,
              })
            ),
          ]
        )
      ),
      selectedSquad?.description
        ? el("div", { className: "info-note", text: selectedSquad.description })
        : null
    )
  );

  clear(ui.selectedChips);
  if (form.relics.length === 0) {
    ui.selectedChips.append(el("div", { className: "muted", text: "尚未携带藏品。" }));
    return;
  }
  form.relics.forEach((item, idx) => {
    const meta = (relicsCatalog || []).find((r) => r.id === item.id || r.name === item.id);
    const counterDesc = meta?.inputs?.counter || null;
    const showLayerInput = Boolean(counterDesc) || (item.layer !== "" && item.layer != null);
    const tags = relicHintTags(meta);

    ui.selectedChips.append(
      el(
        "div",
        {
          className: "chip",
          dataset: { specPath: `/relics/${idx}` },
          title: meta?.description
            ? `${meta.name}：${meta.description}`
            : item.id,
        },
        el("span", { text: meta ? meta.name : item.id }),
        tags.length
          ? el("span", { className: "badge badge-info", text: tags.join(" · ") })
          : null,
        showLayerInput
          ? el("input", {
              type: "number",
              min: 0,
              placeholder: "层数",
              dataset: { specPath: `/relics/${idx}/layer` },
              title: counterDesc ? `${counterDesc}（留空默认 1）` : "藏品层数（留空默认 1）",
              value: item.layer ?? "",
              onChange: (e) => {
                item.layer = e.target.value === "" ? "" : Number(e.target.value);
                onFormChange();
              },
            })
          : null,
        el("button", {
          type: "button",
          className: "btn-icon",
          "aria-label": `移除 ${meta ? meta.name : item.id}`,
          text: "✕",
          onClick: () => {
            form.relics.splice(idx, 1);
            onFormChange();
          },
        })
      )
    );
  });
}

export function renderRelicsPanel(container, ctx) {
  let ui = container._relicsUi;
  if (!ui) {
    let composing = false;
    const squadBox = el("div");
    const searchInput = el("input", {
      type: "search",
      placeholder: "按名称或效果关键词搜索藏品，点击添加",
      "aria-label": "搜索藏品",
    });
    const pickList = el("div", { className: "pick-list", style: "max-height:190px;" });
    const selectedChips = el("div", { className: "chip-list" });

    ui = { squadBox, searchInput, pickList, selectedChips, latestCtx: ctx };
    container._relicsUi = ui;

    const applyFilter = () => {
      ui.latestCtx.onFilterChange(searchInput.value);
      renderRelicPickList(ui, { ...ui.latestCtx, filterText: searchInput.value });
    };
    searchInput.addEventListener("compositionstart", () => {
      composing = true;
    });
    searchInput.addEventListener("compositionend", () => {
      composing = false;
      applyFilter();
    });
    searchInput.addEventListener("input", () => {
      if (!composing) applyFilter();
    });

    clear(container);
    container.append(
      squadBox,
      el("div", { className: "search-row" }, searchInput),
      pickList,
      selectedChips
    );
  }

  ui.latestCtx = ctx;
  if (document.activeElement !== ui.searchInput && ui.searchInput.value !== (ctx.filterText || "")) {
    ui.searchInput.value = ctx.filterText || "";
  }
  renderSquadAndSelectedRelics(ui, ctx);
  renderRelicPickList(ui, ctx);
}
