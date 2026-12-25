import { clear, el } from "./dom.js";

function findOperatorMeta(operatorsCatalog, id) {
  return (operatorsCatalog || []).find((op) => op.id === id || op.name === id) || null;
}

function resolveTemplateMeta(meta, templateId) {
  if (!meta) return null;
  if (templateId && Array.isArray(meta.templates)) {
    const found = meta.templates.find((t) => t.id === templateId);
    if (found) return found;
  }
  return meta;
}

function resolveMaxElite(maxLevels) {
  if (Array.isArray(maxLevels) && maxLevels.length > 0) {
    return maxLevels.length - 1;
  }
  if (maxLevels && typeof maxLevels === "object") {
    const phases = Object.keys(maxLevels).map(Number).filter((phase) => Number.isInteger(phase) && phase >= 0);
    if (phases.length > 0) return Math.max(...phases);
  }
  return 2;
}

function resolveMaxLevelForElite(maxLevels, elite) {
  if (Array.isArray(maxLevels)) return maxLevels[elite];
  if (maxLevels && typeof maxLevels === "object") {
    return maxLevels[String(elite)] ?? maxLevels[elite];
  }
  return undefined;
}

function formatDefaultElite(val) {
  return val === "max" || val == null || val === "" ? "最高精英" : `精${val}`;
}

function formatDefaultLevel(val) {
  return val === "max" || val == null || val === "" ? "满级" : `${val}级`;
}

function formatDefaultModule(val) {
  return val === "max" ? "自动最高常规模组" : "不装备";
}

function getEffectiveElite(op, defaults, activeMeta) {
  const maxElite = resolveMaxElite(activeMeta?.max_levels);
  if (op.elite === "" || op.elite == null) {
    return defaults.elite === "max" || defaults.elite == null || defaults.elite === ""
      ? maxElite
      : Math.min(Number(defaults.elite), maxElite);
  }
  return op.elite === "max" ? maxElite : Number(op.elite);
}

function getSkillUnlockPhase(skill) {
  return skill?.unlock_condition?.phase ?? 0;
}

function formatAttrValue(val) {
  if (val == null) return "—";
  return Number.isInteger(val) ? String(val) : String(Number(val.toFixed(1)));
}

function renderAttributesBarContent(barEl, entry) {
  clear(barEl);
  barEl.className = "op-attributes-bar";
  const attr = entry?.attributes;
  if (!attr) {
    barEl.classList.add("is-muted");
    barEl.textContent = "基础面板计算中…";
    return;
  }
  const hasNumbers = attr.maxHp != null;
  if (!hasNumbers && attr.issue) {
    barEl.classList.add("is-issue");
    barEl.textContent = `面板暂不可用：${attr.issue}`;
    return;
  }
  if (hasNumbers) {
    const items = [
      `生命 ${formatAttrValue(attr.maxHp)}`,
      `攻击 ${formatAttrValue(attr.atk)}`,
      `防御 ${formatAttrValue(attr.def)}`,
      `法抗 ${formatAttrValue(attr.magicResistance)}`,
      `费用 ${formatAttrValue(attr.cost)}`,
      `阻挡 ${formatAttrValue(attr.blockCnt)}`,
      `再部署 ${formatAttrValue(attr.respawnTime)}s`,
      `攻速 ${formatAttrValue(attr.attackSpeed)}`,
    ];
    barEl.append(
      el("span", {
        className: "op-attributes-values",
        text: items.join(" · "),
      })
    );
    if (attr.issue) {
      barEl.append(
        el("span", {
          className: "op-attributes-note",
          text: attr.issue,
        })
      );
    }
  }
}

function describeEffectiveOperator(op, defaults, activeMeta) {
  const effElite = getEffectiveElite(op, defaults, activeMeta);
  const maxLv = resolveMaxLevelForElite(activeMeta?.max_levels, effElite) ?? 90;
  const rawLv = op.level === "" || op.level == null ? defaults.level : op.level;
  const effNumLv = rawLv === "max" || rawLv == null || rawLv === "" ? maxLv : Number(rawLv);
  const effLv = rawLv === "max" || rawLv == null || rawLv === "" ? `${maxLv}级(满)` : `${rawLv}级`;

  const skills = activeMeta?.skills || [];
  const chosenSkillIdx = op.skill || skills[0]?.index;
  const chosenSkill = skills.find((s) => s.index === Number(chosenSkillIdx));
  const skillText = chosenSkill ? `${chosenSkill.index}技能·${chosenSkill.name}` : "无主动技能";

  const effSkillLv =
    op.skill_level === "" || op.skill_level == null ? defaults.skill_level ?? 7 : op.skill_level;
  const effMastery =
    op.mastery === "" || op.mastery == null ? defaults.mastery ?? 0 : op.mastery;
  const effPot =
    op.potential === "" || op.potential == null ? defaults.potential ?? 1 : op.potential;
  const effTrust =
    op.trust === "" || op.trust == null ? defaults.trust ?? 200 : op.trust;

  const modules = (activeMeta?.modules || []).filter((m) => m.selectable !== false);
  const resolveAutoModuleText = () => {
    const unlocked = modules.some(
      (m) =>
        effElite > (m.unlock_phase ?? 0) ||
        (effElite === (m.unlock_phase ?? 0) && effNumLv >= (m.unlock_level ?? 1))
    );
    if (unlocked) return "自动最高常规模组";
    if (modules.length === 0) return "无可用模组";
    if (effElite < 2) return `无可用模组（精${effElite}未解锁）`;
    return "无可用模组（等级未解锁）";
  };

  let modText =
    op.moduleMode === "default"
      ? defaults.module === "max"
        ? resolveAutoModuleText()
        : "不装备"
      : formatDefaultModule(defaults.module);
  if (op.moduleMode === "none") modText = "无模组";
  else if (op.moduleMode === "max") modText = resolveAutoModuleText();
  else if (op.moduleMode === "custom" && op.moduleId) {
    const m = (activeMeta?.modules || []).find((row) => row.id === op.moduleId);
    modText = `${m ? m.name : op.moduleId} ${op.moduleLevel || 1}级`;
  }

  return `当前生效：精${effElite} ${effLv} · ${skillText}（${effSkillLv}级/专${effMastery}） · 潜能${effPot} · 信赖${effTrust}% · ${modText}`;
}

function renderOperatorPickList(ui, ctx) {
  const { operatorsCatalog, filterText, onAddOperator } = ctx;
  const query = (filterText || "").trim().toLowerCase();
  const matches = (operatorsCatalog || []).filter((op) => {
    if (!query) return true;
    return `${op.name} ${op.id}`.toLowerCase().includes(query);
  });

  clear(ui.pickList);
  if (matches.length === 0) {
    ui.pickList.append(el("div", { className: "empty-note", text: "无匹配干员" }));
    return;
  }
  for (const op of matches.slice(0, 80)) {
    const skillNames = (op.skills || []).map((s) => s.name).join(" / ");
    ui.pickList.append(
      el(
        "button",
        {
          type: "button",
          className: "pick-item",
          title: op.id,
          onClick: () => onAddOperator(op),
        },
        el("span", { className: "pick-item-title", text: `+ ${op.name}` }),
        el("span", {
          className: "pick-item-meta",
          text: skillNames || op.id,
        })
      )
    );
  }
}

function renderDefaultsAndSelected(ui, ctx) {
  const { operatorsCatalog, form, operatorAttributes, onFormChange } = ctx;
  const defaults = form.defaults;
  const defaultLevelIsMax = defaults.level === "max" || defaults.level === "" || defaults.level == null;

  clear(ui.defaultsBox);
  ui.defaultsBox.append(
    el(
      "div",
      { className: "sub-card", style: "margin-top:0;margin-bottom:12px;" },
      el(
        "div",
        { className: "sub-card-title" },
        el("span", { text: "全队默认练度" }),
        el("span", { className: "muted", text: "下方干员未单独修改时，统一按此处练度进场" })
      ),
      el(
        "div",
        { className: "form-grid" },
        el(
          "label",
          { className: "field", dataset: { specPath: "/defaults/elite" } },
          el("span", { text: "默认精英化" }),
          el(
            "select",
            {
              onChange: (e) => {
                defaults.elite = e.target.value === "max" ? "max" : Number(e.target.value);
                onFormChange();
              },
            },
            [
              ["max", "最高精英"],
              ["2", "精二"],
              ["1", "精一"],
              ["0", "精零"],
            ].map(([v, label]) =>
              el("option", { value: v, selected: String(defaults.elite) === v, text: label })
            )
          )
        ),
        el(
          "div",
          { className: "field", dataset: { specPath: "/defaults/level" } },
          el("span", { text: "默认等级" }),
          el(
            "div",
            { className: "level-input-row" },
            el("input", {
              type: "number",
              min: 1,
              max: 100,
              disabled: defaultLevelIsMax,
              placeholder: "满级",
              value: defaultLevelIsMax ? "" : defaults.level,
              onChange: (e) => {
                defaults.level = e.target.value === "" ? "max" : Number(e.target.value);
                onFormChange();
              },
            }),
            el(
              "label",
              { className: "check-row", style: "white-space:nowrap;" },
              el("input", {
                type: "checkbox",
                checked: defaultLevelIsMax,
                onChange: (e) => {
                  defaults.level = e.target.checked ? "max" : 60;
                  onFormChange();
                },
              }),
              el("span", { text: "满级" })
            )
          )
        ),
        el(
          "label",
          { className: "field", dataset: { specPath: "/defaults/skill_level" } },
          el("span", { text: "默认技能等级" }),
          el("input", {
            type: "number",
            min: 1,
            max: 7,
            value: defaults.skill_level ?? 7,
            onChange: (e) => {
              defaults.skill_level = e.target.value === "" ? "" : Number(e.target.value);
              onFormChange();
            },
          })
        ),
        el(
          "label",
          { className: "field", dataset: { specPath: "/defaults/mastery" } },
          el("span", { text: "默认专精" }),
          el("input", {
            type: "number",
            min: 0,
            max: 3,
            value: defaults.mastery ?? 0,
            onChange: (e) => {
              defaults.mastery = e.target.value === "" ? "" : Number(e.target.value);
              onFormChange();
            },
          })
        ),
        el(
          "label",
          { className: "field", dataset: { specPath: "/defaults/module" } },
          el("span", { text: "默认模组" }),
          el(
            "select",
            {
              onChange: (e) => {
                defaults.module = e.target.value === "max" ? "max" : null;
                onFormChange();
              },
            },
            [
              ["none", "不装备"],
              ["max", "自动最高常规模组"],
            ].map(([v, label]) =>
              el("option", {
                value: v,
                selected: (defaults.module === "max" ? "max" : "none") === v,
                text: label,
              })
            )
          )
        ),
        el(
          "label",
          { className: "field", dataset: { specPath: "/defaults/trust" } },
          el("span", { text: "默认信赖" }),
          el("input", {
            type: "number",
            min: 0,
            max: 200,
            value: defaults.trust ?? 200,
            onChange: (e) => {
              defaults.trust = e.target.value === "" ? "" : Number(e.target.value);
              onFormChange();
            },
          })
        ),
        el(
          "label",
          { className: "field", dataset: { specPath: "/defaults/potential" } },
          el("span", { text: "默认潜能" }),
          el("input", {
            type: "number",
            min: 1,
            max: 6,
            value: defaults.potential ?? 1,
            onChange: (e) => {
              defaults.potential = e.target.value === "" ? "" : Number(e.target.value);
              onFormChange();
            },
          })
        )
      )
    )
  );

  clear(ui.selectedList);
  if (form.operators.length === 0) {
    ui.selectedList.append(
      el("div", { className: "empty-note", text: "尚未添加参战干员，请从上方搜索并点击添加。" })
    );
    return;
  }

  form.operators.forEach((op, index) => {
    const baseMeta = findOperatorMeta(operatorsCatalog, op.id);
    const activeMeta = resolveTemplateMeta(baseMeta, op.template);
    const skills = activeMeta?.skills || [];
    const modules = (activeMeta?.modules || []).filter((m) => m.selectable !== false);
    const templates = baseMeta?.templates || [];
    const maxElite = resolveMaxElite(activeMeta?.max_levels);
    const effElite = getEffectiveElite(op, defaults, activeMeta);
    const opLevelIsMax = op.level === "max";

    const attrBar = el("div", {
      className: "op-attributes-bar",
      dataset: { opAttrIndex: String(index) },
      title: "含精英化、等级、信赖度、潜能与模组属性；不含分队、藏品等局内加成",
    });
    renderAttributesBarContent(attrBar, operatorAttributes?.[index]);

    const card = el(
      "div",
      { className: "operator-card", dataset: { specPath: `/operators/${index}` } },
      el(
        "div",
        { className: "operator-card-head" },
        el(
          "div",
          { className: "row-inline" },
          el("span", {
            className: "operator-name",
            title: op.id,
            text: `${index + 1}. ${baseMeta ? baseMeta.name : op.id}`,
          }),
          op.emergency ? el("span", { className: "badge badge-warn", text: "临时/紧急招募" }) : null
        ),
        el(
          "div",
          { className: "operator-actions" },
          el(
            "label",
            { className: "check-row", style: "font-size:12px;" },
            el("input", {
              type: "checkbox",
              checked: Boolean(op.emergency),
              onChange: (e) => {
                op.emergency = e.target.checked;
                onFormChange();
              },
            }),
            el("span", { text: "临时招募" })
          ),
          el("button", {
            type: "button",
            className: "btn btn-sm btn-ghost",
            text: "移除",
            onClick: () => {
              form.operators.splice(index, 1);
              if (Array.isArray(operatorAttributes)) {
                operatorAttributes.splice(index, 1);
              }
              onFormChange();
            },
          })
        )
      ),
      el("div", {
        className: "op-effective-summary",
        text: describeEffectiveOperator(op, defaults, activeMeta),
      }),
      attrBar
    );

    const grid = el("div", { className: "form-grid" });

    if (templates.length > 0) {
      grid.append(
        el(
          "label",
          { className: "field", dataset: { specPath: `/operators/${index}/template` } },
          el("span", { text: "升变 / 形态" }),
          el(
            "select",
            {
              onChange: (e) => {
                op.template = e.target.value;
                op.skill = "";
                op.moduleMode = "default";
                op.moduleId = "";
                onFormChange();
              },
            },
            [
              el("option", { value: "", selected: !op.template, text: "默认形态" }),
              ...templates.map((t) =>
                el("option", {
                  value: t.id,
                  selected: op.template === t.id,
                  text: t.name || t.id,
                })
              ),
            ]
          )
        )
      );
    }

    if (skills.length > 0) {
      grid.append(
        el(
          "label",
          { className: "field", dataset: { specPath: `/operators/${index}/skill` } },
          el("span", { text: "出战技能" }),
          el(
            "select",
            {
              onChange: (e) => {
                op.skill = e.target.value === "" ? "" : Number(e.target.value);
                onFormChange();
              },
            },
            skills.map((s) => {
              const unlockPhase = getSkillUnlockPhase(s);
              return el("option", {
                value: s.index,
                selected: Number(op.skill || skills[0].index) === s.index,
                text:
                  unlockPhase > effElite
                    ? `${s.index}技能 · ${s.name}（需精${unlockPhase}）`
                    : `${s.index}技能 · ${s.name}`,
              });
            })
          )
        )
      );
    }

    grid.append(
      el(
        "label",
        { className: "field", dataset: { specPath: `/operators/${index}/elite` } },
        el("span", { text: "精英化" }),
        el(
          "select",
          {
            onChange: (e) => {
              op.elite =
                e.target.value === ""
                  ? ""
                  : e.target.value === "max"
                    ? "max"
                    : Number(e.target.value);
              const nextElite = getEffectiveElite(op, defaults, activeMeta);
              if (skills.length > 0) {
                const currentSkillIdx = Number(op.skill || skills[0].index);
                const currentSkill = skills.find((s) => s.index === currentSkillIdx);
                if (currentSkill && getSkillUnlockPhase(currentSkill) > nextElite) {
                  const unlocked = skills.filter((s) => getSkillUnlockPhase(s) <= nextElite);
                  if (unlocked.length > 0) {
                    op.skill = unlocked[unlocked.length - 1].index;
                  }
                }
              }
              if (
                nextElite < 2 &&
                op.mastery !== "" &&
                op.mastery != null &&
                Number(op.mastery) > 0
              ) {
                op.mastery = 0;
              }
              onFormChange();
            },
          },
          [
            el("option", {
              value: "",
              selected: op.elite === "",
              text: `跟随全队（${formatDefaultElite(defaults.elite)}）`,
            }),
            el("option", { value: "max", selected: op.elite === "max", text: "最高精英" }),
            ...Array.from({ length: maxElite + 1 }, (_, e) =>
              el("option", {
                value: String(e),
                selected: op.elite === e,
                text: `精${e}（上限 ${resolveMaxLevelForElite(activeMeta?.max_levels, e) ?? "?"} 级）`,
              })
            ),
          ]
        )
      ),
      el(
        "div",
        { className: "field", dataset: { specPath: `/operators/${index}/level` } },
        el("span", { text: "等级" }),
        el(
          "div",
          { className: "level-input-row" },
          el("input", {
            type: "number",
            min: 1,
            max: 100,
            disabled: opLevelIsMax,
            placeholder: `默认（${formatDefaultLevel(defaults.level)}）`,
            value: opLevelIsMax ? "" : op.level ?? "",
            onChange: (e) => {
              op.level = e.target.value === "" ? "" : Number(e.target.value);
              onFormChange();
            },
          }),
          el(
            "label",
            { className: "check-row", style: "white-space:nowrap;" },
            el("input", {
              type: "checkbox",
              checked: opLevelIsMax,
              onChange: (e) => {
                op.level = e.target.checked ? "max" : "";
                onFormChange();
              },
            }),
            el("span", { text: "满级" })
          )
        )
      ),
      el(
        "label",
        { className: "field", dataset: { specPath: `/operators/${index}/skill_level` } },
        el("span", { text: "技能等级" }),
        el("input", {
          type: "number",
          min: 1,
          max: 7,
          placeholder: `默认（${defaults.skill_level ?? 7}级）`,
          value: op.skill_level ?? "",
          onChange: (e) => {
            op.skill_level = e.target.value === "" ? "" : Number(e.target.value);
            onFormChange();
          },
        })
      ),
      el(
        "label",
        { className: "field", dataset: { specPath: `/operators/${index}/mastery` } },
        el("span", { text: "专精等级" }),
        el("input", {
          type: "number",
          min: 0,
          max: 3,
          placeholder: `默认（专${defaults.mastery ?? 0}）`,
          value: op.mastery ?? "",
          onChange: (e) => {
            op.mastery = e.target.value === "" ? "" : Number(e.target.value);
            onFormChange();
          },
        })
      ),
      el(
        "label",
        { className: "field", dataset: { specPath: `/operators/${index}/potential` } },
        el("span", { text: "潜能等级" }),
        el("input", {
          type: "number",
          min: 1,
          max: activeMeta?.max_potential || 6,
          placeholder: `默认（潜${defaults.potential ?? 1}）`,
          value: op.potential ?? "",
          onChange: (e) => {
            op.potential = e.target.value === "" ? "" : Number(e.target.value);
            onFormChange();
          },
        })
      ),
      el(
        "label",
        { className: "field", dataset: { specPath: `/operators/${index}/trust` } },
        el("span", { text: "信赖度" }),
        el("input", {
          type: "number",
          min: 0,
          max: 200,
          placeholder: `默认（${defaults.trust ?? 200}%）`,
          value: op.trust ?? "",
          onChange: (e) => {
            op.trust = e.target.value === "" ? "" : Number(e.target.value);
            onFormChange();
          },
        })
      ),
      el(
        "label",
        { className: "field", dataset: { specPath: `/operators/${index}/module` } },
        el("span", { text: "模组" }),
        el(
          "select",
          {
            onChange: (e) => {
              const val = e.target.value;
              if (val === "default" || val === "none" || val === "max") {
                op.moduleMode = val;
                op.moduleId = "";
              } else {
                op.moduleMode = "custom";
                op.moduleId = val;
                op.moduleLevel = op.moduleLevel || 3;
              }
              onFormChange();
            },
          },
          [
            el("option", {
              value: "default",
              selected: op.moduleMode === "default",
              text: `跟随全队（${formatDefaultModule(defaults.module)}）`,
            }),
            el("option", { value: "none", selected: op.moduleMode === "none", text: "不装备" }),
            el("option", {
              value: "max",
              selected: op.moduleMode === "max",
              text: "自动最高常规模组",
            }),
            ...modules.map((m) =>
              el("option", {
                value: m.id,
                selected: op.moduleMode === "custom" && op.moduleId === m.id,
                text: m.name,
              })
            ),
          ]
        )
      )
    );

    if (op.moduleMode === "custom" && op.moduleId) {
      grid.append(
        el(
          "label",
          { className: "field" },
          el("span", { text: "模组等级" }),
          el("input", {
            type: "number",
            min: 1,
            max: 3,
            value: op.moduleLevel ?? 3,
            onChange: (e) => {
              op.moduleLevel = Number(e.target.value || 1);
              onFormChange();
            },
          })
        )
      );
    }

    card.append(grid);
    ui.selectedList.append(card);
  });
}

export function renderSquadBuilder(container, ctx) {
  let ui = container._squadUi;
  if (!ui) {
    let composing = false;
    const defaultsBox = el("div");
    const searchInput = el("input", {
      type: "search",
      placeholder: "搜索干员中文名或编号，点击添加到编队（如 维什戴尔）",
      "aria-label": "搜索干员",
    });
    const pickList = el("div", { className: "pick-list", style: "max-height:170px;" });
    const selectedList = el("div", { className: "operator-list" });

    ui = { defaultsBox, searchInput, pickList, selectedList, latestCtx: ctx };
    container._squadUi = ui;

    const applyFilter = () => {
      ui.latestCtx.onFilterChange(searchInput.value);
      renderOperatorPickList(ui, { ...ui.latestCtx, filterText: searchInput.value });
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
      defaultsBox,
      el("div", { className: "search-row" }, searchInput),
      pickList,
      selectedList
    );
  }

  ui.latestCtx = ctx;
  if (document.activeElement !== ui.searchInput && ui.searchInput.value !== (ctx.filterText || "")) {
    ui.searchInput.value = ctx.filterText || "";
  }
  renderDefaultsAndSelected(ui, ctx);
  renderOperatorPickList(ui, ctx);
}

export function updateOperatorAttributesView(container, operatorAttributes) {
  const ui = container?._squadUi;
  if (!ui) return;
  const bars = ui.selectedList.querySelectorAll("[data-op-attr-index]");
  for (const bar of bars) {
    const idx = Number(bar.dataset.opAttrIndex);
    renderAttributesBarContent(bar, operatorAttributes?.[idx]);
  }
}
