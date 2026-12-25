import { clear, el } from "./dom.js";

const ENUM_LABELS = {
  normal: "普通区域",
  portal: "特殊 / 传送区域",
  UP: "向上 (UP)",
  RIGHT: "向右 (RIGHT)",
  DOWN: "向下 (DOWN)",
  LEFT: "向左 (LEFT)",
};

function lookupSchema(topicSchema, pointerPath) {
  const parts = pointerPath.replace(/^\/topic\/?/, "").split("/").filter(Boolean);
  let node = topicSchema;
  for (const part of parts) {
    if (!node || !node.properties || !node.properties[part]) return null;
    node = node.properties[part];
  }
  return node;
}

function getNestedValue(obj, pointerPath) {
  const parts = pointerPath.replace(/^\/topic\/?/, "").split("/").filter(Boolean);
  let cur = obj;
  for (const part of parts) {
    if (!cur || typeof cur !== "object") return undefined;
    cur = cur[part];
  }
  return cur;
}

function setNestedValue(obj, pointerPath, value) {
  const parts = pointerPath.replace(/^\/topic\/?/, "").split("/").filter(Boolean);
  if (parts.length === 0) return;
  let cur = obj;
  for (let i = 0; i < parts.length - 1; i++) {
    const key = parts[i];
    if (!cur[key] || typeof cur[key] !== "object") cur[key] = {};
    cur = cur[key];
  }
  const leaf = parts[parts.length - 1];
  if (value === undefined || value === "" || value === null) {
    delete cur[leaf];
  } else {
    cur[leaf] = value;
  }
}

function resolveCatalogSource(extensions, source) {
  if (!source || !extensions) return null;
  const parts = source.split(".");
  let cur = extensions[parts[0]];
  for (let i = 1; i < parts.length; i++) {
    if (!cur || typeof cur !== "object") return null;
    cur = cur[parts[i]];
  }
  return Array.isArray(cur) ? cur : null;
}

function optionValueAndLabel(row) {
  if (typeof row === "string" || typeof row === "number") {
    return [String(row), String(row)];
  }
  const value = row.grade ?? row.id ?? row.code ?? row.name ?? "";
  const title = row.name || row.title || row.label || String(value);
  return [String(value), title];
}

function getCurrentGradeMeta(extensions, form) {
  const grades =
    extensions?.exploration?.grade_details ||
    extensions?.exploration?.grades ||
    [];
  const grade = form.topic?.exploration?.grade;
  if (grade == null || grade === "") return null;
  return grades.find((g) => Number(g.grade) === Number(grade)) || null;
}

function groupMainWeathers(rows) {
  const byType = new Map();
  for (const row of rows || []) {
    const key = row.type || row.name;
    if (!byType.has(key)) {
      byType.set(key, { type: key, name: row.name, items: [] });
    }
    byType.get(key).items.push(row);
  }
  return Array.from(byType.values());
}

function pickWeatherForPhase(group, phase) {
  if (!group) return null;
  if (phase && phase !== "无") {
    const exact = group.items.find((item) => item.phase === phase);
    if (exact) return exact;
  }
  return group.items[0] || null;
}

function syncWeatherWithGrade(extensions, form) {
  const gradeMeta = getCurrentGradeMeta(extensions, form);
  const phase = gradeMeta?.weather_phase;
  const currentId = form.topic?.exploration?.main_weather_id;
  if (!currentId) return;
  if (phase === "无") {
    delete form.topic.exploration.main_weather_id;
    delete form.topic.exploration.in_weather;
    delete form.topic.exploration.is_weather_source;
    return;
  }
  if (phase) {
    const rows = extensions?.exploration?.main_weathers || [];
    const currentRow = rows.find((r) => r.id === currentId);
    if (currentRow) {
      const target = rows.find(
        (r) =>
          (r.type || r.name) === (currentRow.type || currentRow.name) &&
          r.phase === phase
      );
      if (target) {
        form.topic.exploration.main_weather_id = target.id;
      }
    }
  }
}

function makeSearchableList({ placeholder, items, filterText, onFilterText, renderItem }) {
  let composing = false;
  const input = el("input", {
    type: "search",
    value: filterText || "",
    placeholder,
    "aria-label": placeholder,
  });
  const list = el("div", { className: "pick-list", style: "max-height:150px;" });

  const paintList = (text) => {
    const q = (text || "").trim().toLowerCase();
    const matched = items.filter((item) => {
      if (!q) return true;
      return `${item.name || ""} ${item.description || ""} ${item.battle_trigger || ""} ${item.id || ""}`
        .toLowerCase()
        .includes(q);
    });
    clear(list);
    if (matched.length === 0) {
      list.append(el("div", { className: "empty-note", text: "无匹配项" }));
      return;
    }
    for (const row of matched.slice(0, 60)) {
      list.append(renderItem(row));
    }
  };

  input.addEventListener("compositionstart", () => {
    composing = true;
  });
  input.addEventListener("compositionend", () => {
    composing = false;
    onFilterText(input.value);
    paintList(input.value);
  });
  input.addEventListener("input", () => {
    if (!composing) {
      onFilterText(input.value);
      paintList(input.value);
    }
  });

  paintList(filterText || "");
  return el("div", { className: "form-stack" }, input, list);
}

function renderTopicField(field, topicSchema, extensions, form, filters, onFormChange) {
  if (field.path === "/topic/is_hunting") {
    return null;
  }
  const schema = lookupSchema(topicSchema, field.path) || {};
  const currentValue = getNestedValue(form.topic, field.path);
  const sourceRows = resolveCatalogSource(extensions, field.source);
  const helpText = field.description || "";

  // 区域选择：自动同步区域类型，并在关联字段为空时预填合理初值
  if (field.path === "/topic/exploration/zone_id" && sourceRows) {
    return el(
      "label",
      { className: "field", title: helpText },
      el("span", { text: field.label }),
      el(
        "select",
        {
          onChange: (e) => {
            const zoneId = e.target.value;
            if (!zoneId) {
              setNestedValue(form.topic, field.path, undefined);
              onFormChange();
              return;
            }
            setNestedValue(form.topic, field.path, zoneId);
            const zoneRow = sourceRows.find((z) => z.id === zoneId);
            if (zoneRow?.region_kind) {
              setNestedValue(form.topic, "/topic/exploration/region_kind", zoneRow.region_kind);
              if (zoneRow.region_kind === "normal") {
                const m = /(\d+)$/.exec(zoneId);
                const inferredFloor = m ? Number(m[1]) : null;
                if (inferredFloor && inferredFloor >= 1) {
                  setNestedValue(form.topic, "/topic/exploration/floor", inferredFloor);
                  setNestedValue(form.topic, "/topic/exploration/zone_index", inferredFloor - 1);
                  setNestedValue(
                    form.topic,
                    "/topic/exploration/normal_zone_visits",
                    inferredFloor
                  );
                }
              }
            }
            onFormChange();
          },
        },
        [
          el("option", { value: "", selected: !currentValue, text: "未指定" }),
          ...sourceRows.map((row) =>
            el("option", {
              value: row.id,
              selected: currentValue === row.id,
              text: row.name,
            })
          ),
        ]
      ),
      helpText ? el("span", { className: "field-help", text: helpText }) : null
    );
  }

  // 保密等级：显示规则与实托邦阶段，并联动实托邦理念
  if (field.path === "/topic/exploration/grade" && sourceRows) {
    const gradeRows = extensions?.exploration?.grade_details || sourceRows;
    const selectedGrade = getCurrentGradeMeta(extensions, form);
    return el(
      "div",
      { className: "form-stack", style: "grid-column: 1 / -1;" },
      el(
        "label",
        { className: "field", style: "max-width:320px;" },
        el("span", { text: "保密等级（难度）" }),
        el(
          "select",
          {
            onChange: (e) => {
              const raw = e.target.value;
              setNestedValue(
                form.topic,
                field.path,
                raw === "" ? undefined : Number(raw)
              );
              syncWeatherWithGrade(extensions, form);
              onFormChange();
            },
          },
          [
            el("option", { value: "", selected: currentValue == null, text: "未指定（默认）" }),
            ...gradeRows.map((g) => {
              const phaseTag = g.weather_phase ? ` · 实托邦:${g.weather_phase}` : "";
              return el("option", {
                value: String(g.grade),
                selected: currentValue != null && Number(currentValue) === Number(g.grade),
                text: `保密等级 ${g.grade}${phaseTag}`,
              });
            }),
          ]
        )
      ),
      selectedGrade
        ? el("div", {
            className: "info-note",
            text: `保密等级 ${selectedGrade.grade}${selectedGrade.weather_phase ? `（实托邦阶段：${selectedGrade.weather_phase}）` : ""}${selectedGrade.description ? `：${selectedGrade.description}` : "：无额外特殊规则词条（具体敌方数值修正见右侧进场前状态确认）。"}`,
          })
        : null
    );
  }

  // 实托邦理念：按理念去重，与保密等级阶段联动
  if (field.path === "/topic/exploration/main_weather_id" && sourceRows) {
    const gradeMeta = getCurrentGradeMeta(extensions, form);
    const phase = gradeMeta?.weather_phase || null;
    const disabled = phase === "无";
    const groups = groupMainWeathers(sourceRows);
    const currentRow = sourceRows.find((r) => r.id === currentValue) || null;
    const currentType = currentRow ? currentRow.type || currentRow.name : "";

    return el(
      "div",
      { className: "form-stack", style: "grid-column: 1 / -1;" },
      el(
        "label",
        { className: "field", style: "max-width:320px;" },
        el("span", {
          text: `实托邦理念${phase && phase !== "无" ? `（当前难度自动对应：${phase}）` : ""}`,
        }),
        el(
          "select",
          {
            disabled,
            onChange: (e) => {
              const chosenType = e.target.value;
              if (!chosenType) {
                setNestedValue(form.topic, field.path, undefined);
              } else {
                const group = groups.find((g) => g.type === chosenType);
                const match = pickWeatherForPhase(group, phase);
                setNestedValue(form.topic, field.path, match ? match.id : undefined);
              }
              onFormChange();
            },
          },
          [
            el("option", {
              value: "",
              selected: !currentType,
              text: disabled ? "当前保密等级未开启实托邦理念" : "未指定",
            }),
            ...groups.map((g) =>
              el("option", {
                value: g.type,
                selected: currentType === g.type,
                text: g.name,
              })
            ),
          ]
        )
      ),
      currentRow?.description
        ? el("div", {
            className: "info-note",
            text: `${currentRow.name}${currentRow.phase ? `（${currentRow.phase}）` : ""}：${currentRow.description}`,
          })
        : null
    );
  }

  // 实托邦方针：带中文效果说明
  if (field.path === "/topic/exploration/sub_weather_id" && sourceRows) {
    const currentRow = sourceRows.find((r) => r.id === currentValue) || null;
    return el(
      "div",
      { className: "form-stack", style: "grid-column: 1 / -1;" },
      el(
        "label",
        { className: "field", style: "max-width:320px;" },
        el("span", { text: "实托邦方针" }),
        el(
          "select",
          {
            onChange: (e) => {
              setNestedValue(form.topic, field.path, e.target.value || undefined);
              onFormChange();
            },
          },
          [
            el("option", { value: "", selected: !currentValue, text: "未指定" }),
            ...sourceRows.map((row) =>
              el("option", {
                value: row.id,
                selected: currentValue === row.id,
                text: row.name,
              })
            ),
          ]
        )
      ),
      currentRow?.description
        ? el("div", { className: "info-note", text: `${currentRow.name}：${currentRow.description}` })
        : null
    );
  }

  // 零件库存：带 IME 中文检索 + 效果提示
  if (field.path === "/topic/scraps/items") {
    const items = currentValue && typeof currentValue === "object" ? currentValue : {};
    const wrap = el("div", { className: "form-stack", style: "grid-column: 1 / -1;" });
    wrap.append(el("span", { className: "muted", text: "零件与数量（支持按名称或效果检索）" }));

    if (sourceRows && sourceRows.length > 0) {
      wrap.append(
        makeSearchableList({
          placeholder: "搜索零件名称或效果，点击添加到库存（如 白模鸟 / 恋心草）",
          items: sourceRows,
          filterText: filters.scrap,
          onFilterText: (text) => {
            filters.scrap = text;
          },
          renderItem: (row) =>
            el(
              "button",
              {
                type: "button",
                className: "pick-item",
                title: `${row.name} (${row.id})`,
                onClick: () => {
                  const next = { ...items, [row.id]: (Number(items[row.id]) || 0) + 1 };
                  setNestedValue(form.topic, field.path, next);
                  onFormChange();
                },
              },
              el("span", { className: "pick-item-title", text: `+ ${row.name}` }),
              row.battle_trigger || row.description
                ? el("span", {
                    className: "pick-item-desc",
                    text: row.battle_trigger || row.description,
                  })
                : null
            ),
        })
      );
    }

    const chips = el("div", { className: "chip-list" });
    for (const [scrapId, count] of Object.entries(items)) {
      const match = (sourceRows || []).find((r) => (r.id || r) === scrapId);
      chips.append(
        el(
          "div",
          {
            className: "chip",
            title: match?.battle_trigger || match?.description || scrapId,
          },
          el("span", { text: match?.name || scrapId }),
          el("input", {
            type: "number",
            min: 1,
            max: 99,
            value: count,
            onChange: (e) => {
              const next = { ...items, [scrapId]: Math.max(1, Number(e.target.value || 1)) };
              setNestedValue(form.topic, field.path, next);
              onFormChange();
            },
          }),
          el("button", {
            type: "button",
            className: "btn-icon",
            text: "✕",
            onClick: () => {
              const next = { ...items };
              delete next[scrapId];
              setNestedValue(form.topic, field.path, Object.keys(next).length ? next : undefined);
              onFormChange();
            },
          })
        )
      );
    }
    if (chips.childElementCount === 0) {
      chips.append(el("span", { className: "muted", text: "尚未添加零件。" }));
    }
    wrap.append(chips);
    return wrap;
  }

  // 数组多选（生命游戏支持一键全选，乌托邦不支持全选）
  if (schema.type === "array" && sourceRows) {
    const selected = Array.isArray(currentValue) ? currentValue : [];
    const allowSelectAll = field.path === "/topic/exploration/developments";
    const allValues = sourceRows.map((row) => optionValueAndLabel(row)[0]);

    const header = el(
      "div",
      { className: "row-inline", style: "justify-content:space-between;" },
      el("span", {
        className: "muted",
        text: `${field.label}（已选 ${selected.length} / ${sourceRows.length}）`,
      }),
      allowSelectAll
        ? el(
            "div",
            { className: "row-inline" },
            el("button", {
              type: "button",
              className: "btn btn-sm btn-ghost",
              text: "全选",
              onClick: () => {
                setNestedValue(form.topic, field.path, [...new Set(allValues)]);
                onFormChange();
              },
            }),
            el("button", {
              type: "button",
              className: "btn btn-sm btn-ghost",
              text: "清空",
              onClick: () => {
                setNestedValue(form.topic, field.path, undefined);
                onFormChange();
              },
            })
          )
        : null
    );

    const wrap = el(
      "div",
      { className: "form-stack", style: "grid-column: 1 / -1;" },
      header,
      el(
        "div",
        { className: "chip-list" },
        sourceRows.map((row) => {
          const [val, label] = optionValueAndLabel(row);
          const checked = selected.includes(val);
          return el(
            "label",
            {
              className: "chip check-row",
              title: row.description || label,
            },
            el("input", {
              type: "checkbox",
              checked,
              onChange: (e) => {
                const next = e.target.checked
                  ? [...new Set([...selected, val])]
                  : selected.filter((v) => v !== val);
                setNestedValue(form.topic, field.path, next.length ? next : undefined);
                onFormChange();
              },
            }),
            el("span", { text: label })
          );
        })
      )
    );
    return wrap;
  }

  // 布尔开关
  if (schema.type === "boolean") {
    return el(
      "div",
      { className: "field", title: helpText },
      el(
        "label",
        { className: "check-row", style: "min-height:34px;" },
        el("input", {
          type: "checkbox",
          checked: Boolean(currentValue),
          onChange: (e) => {
            setNestedValue(form.topic, field.path, e.target.checked ? true : undefined);
            onFormChange();
          },
        }),
        el("span", { text: field.label })
      ),
      helpText ? el("span", { className: "field-help", text: helpText }) : null
    );
  }

  // 枚举或目录单选下拉
  if (Array.isArray(schema.enum) || sourceRows) {
    const options = Array.isArray(schema.enum)
      ? schema.enum.map((v) => [String(v), ENUM_LABELS[v] || String(v)])
      : sourceRows.map(optionValueAndLabel);
    const isInt = schema.type === "integer";
    return el(
      "label",
      { className: "field", title: helpText },
      el("span", { text: field.label }),
      el(
        "select",
        {
          onChange: (e) => {
            const raw = e.target.value;
            if (raw === "") {
              setNestedValue(form.topic, field.path, undefined);
            } else {
              setNestedValue(form.topic, field.path, isInt ? Number(raw) : raw);
            }
            onFormChange();
          },
        },
        [
          el("option", { value: "", selected: currentValue == null, text: "未指定" }),
          ...options.map(([val, label]) =>
            el("option", {
              value: val,
              selected: currentValue != null && String(currentValue) === val,
              text: label,
            })
          ),
        ]
      ),
      helpText ? el("span", { className: "field-help", text: helpText }) : null
    );
  }

  // 整数输入
  if (schema.type === "integer") {
    return el(
      "label",
      { className: "field", title: helpText },
      el("span", { text: field.label }),
      el("input", {
        type: "number",
        min: schema.minimum,
        max: schema.maximum,
        placeholder: "默认",
        value: currentValue ?? "",
        onChange: (e) => {
          const raw = e.target.value;
          setNestedValue(form.topic, field.path, raw === "" ? undefined : Number(raw));
          onFormChange();
        },
      }),
      helpText ? el("span", { className: "field-help", text: helpText }) : null
    );
  }

  // 默认文本输入
  return el(
    "label",
    { className: "field", title: helpText },
    el("span", { text: field.label }),
    el("input", {
      type: "text",
      placeholder: "默认",
      value: currentValue ?? "",
      onChange: (e) => {
        setNestedValue(form.topic, field.path, e.target.value.trim() || undefined);
        onFormChange();
      },
    }),
    helpText ? el("span", { className: "field-help", text: helpText }) : null
  );
}

function makeDetails(key, title, bodyChildren, openAccordions, onToggleAccordion) {
  const details = el(
    "details",
    { open: openAccordions.has(key), dataset: { accordionKey: key } },
    el("summary", { text: title }),
    el("div", { className: "accordion-body" }, ...bodyChildren)
  );
  details.addEventListener("toggle", () => {
    onToggleAccordion(key, details.open);
  });
  return details;
}

function renderOperatorCheckboxes(form, operatorsCatalog, selectedIds, onToggle) {
  const uniqueOps = [];
  const seen = new Set();
  for (const op of form.operators) {
    if (seen.has(op.id)) continue;
    seen.add(op.id);
    const meta = (operatorsCatalog || []).find((row) => row.id === op.id || row.name === op.id);
    uniqueOps.push({ id: op.id, name: meta ? meta.name : op.id });
  }
  if (uniqueOps.length === 0) {
    return el("span", { className: "muted", text: "请先在上方添加参战干员后再勾选受益者。" });
  }
  return el(
    "div",
    { className: "chip-list", style: "margin-top:4px;" },
    uniqueOps.map((op) =>
      el(
        "label",
        { className: "chip check-row" },
        el("input", {
          type: "checkbox",
          checked: selectedIds.includes(op.id) || selectedIds.includes(op.name),
          onChange: (e) => onToggle(op.id, e.target.checked),
        }),
        el("span", { text: op.name })
      )
    )
  );
}

export function renderAdvancedPanel(container, ctx) {
  clear(container);
  const {
    topicDescriptor,
    catalogExtensions,
    operatorsCatalog,
    relicsCatalog,
    filters,
    form,
    openAccordions,
    onToggleAccordion,
    onFormChange,
  } = ctx;

  const accordion = el("div", { className: "accordion" });

  // 按 topicDescriptor.fields 分组动态渲染主题扩展
  const fields = topicDescriptor?.fields || [];
  const topicSchema = topicDescriptor?.topic_schema || {};
  const grouped = new Map();
  for (const field of fields) {
    if (field.path === "/topic/is_hunting") continue;
    const group = field.group || "主题扩展";
    if (!grouped.has(group)) grouped.set(group, []);
    grouped.get(group).push(field);
  }

  for (const [groupName, groupFields] of grouped.entries()) {
    const grid = el("div", { className: "form-grid" });
    for (const field of groupFields) {
      const node = renderTopicField(
        field,
        topicSchema,
        catalogExtensions,
        form,
        filters,
        onFormChange
      );
      if (node) {
        node.dataset.specPath = field.path;
        grid.append(node);
      }
    }
    accordion.append(
      makeDetails(
        `topic:${groupName}`,
        `主题参数 · ${groupName}`,
        [grid],
        openAccordions,
        onToggleAccordion
      )
    );
  }

  // 入场状态与随机种子（精简标签确保底部严格对齐）
  const entryGrid = el(
    "div",
    { className: "form-grid" },
    ...[
      ["hp", "当前生命", 1, ""],
      ["max_hp", "生命上限", 1, ""],
      ["shield", "临时生命（护盾）", 0, ""],
      ["gold", "源石锭", 0, ""],
      ["remain_population", "剩余希望", 0, ""],
      [
        "initial_cost",
        "覆盖基础初始费（可选）",
        0,
        "平时留空即可（沿用关卡原版初始费）；仅自定义开局基础费测试时填写。",
      ],
    ].map(([key, label, min, help]) =>
      el(
        "label",
        { className: "field", title: help, dataset: { specPath: `/entry/${key}` } },
        el("span", { text: label }),
        el("input", {
          type: "number",
          min,
          placeholder: key === "initial_cost" ? "留空沿用原版" : "",
          value: form.entry[key] ?? "",
          onChange: (e) => {
            form.entry[key] = e.target.value === "" ? "" : Number(e.target.value);
            onFormChange();
          },
        }),
        help ? el("span", { className: "field-help", text: help }) : null
      )
    ),
    el(
      "div",
      {
        className: "field field-seed",
        title: "留空默认每次开战自动随机生成；勾选「手动选择种子」后按固定种子进场。",
        dataset: { specPath: "/seed" },
      },
      el("span", { text: form.manualSeed ? "随机种子（必填）" : "随机种子" }),
      el(
        "div",
        { className: "seed-input-row" },
        el("input", {
          type: "number",
          min: 0,
          max: 2147483646,
          step: 1,
          disabled: !form.manualSeed,
          required: Boolean(form.manualSeed),
          placeholder: form.manualSeed ? "请输入固定种子（必填）" : "留空默认随机生成",
          value: form.manualSeed ? (form.seed ?? "") : "",
          onChange: (e) => {
            form.seed = e.target.value === "" ? "" : Number(e.target.value);
            onFormChange();
          },
        }),
        el(
          "label",
          { className: "check-row seed-manual-toggle" },
          el("input", {
            type: "checkbox",
            checked: Boolean(form.manualSeed),
            onChange: (e) => {
              form.manualSeed = e.target.checked;
              if (!form.manualSeed) {
                form.seed = "";
              }
              onFormChange();
            },
          }),
          el("span", { text: "手动选择种子" })
        )
      ),
      el("span", {
        className: "field-help",
        text: form.manualSeed
          ? "已启用固定种子，请填写 0 ~ 2147483646 之间的整数。"
          : "未勾选时留空，每次开战自动随机生成。",
      })
    )
  );

  // 既有干员增益：可检索选择 + 勾选当前参战干员
  const charBuffCatalog = catalogExtensions?.exploration?.char_buffs || [];
  const buffsWrap = el(
    "div",
    { className: "sub-card", dataset: { specPath: "/entry/char_buffs" } },
    el("div", { className: "sub-card-title", text: "既有干员增益（战前已绑定的干员强化）" }),
    charBuffCatalog.length > 0
      ? makeSearchableList({
          placeholder: "搜索增益名称或效果，点击添加",
          items: charBuffCatalog,
          filterText: filters.charBuff,
          onFilterText: (text) => {
            filters.charBuff = text;
          },
          renderItem: (row) =>
            el(
              "button",
              {
                type: "button",
                className: "pick-item",
                title: row.id,
                onClick: () => {
                  if (!form.entry.char_buffs.some((b) => b.id === row.id)) {
                    form.entry.char_buffs.push({ id: row.id, operators: [] });
                    onFormChange();
                  }
                },
              },
              el("span", { className: "pick-item-title", text: `+ ${row.name}` }),
              row.description
                ? el("span", { className: "pick-item-desc", text: row.description })
                : null
            ),
        })
      : el("div", { className: "muted", text: "当前主题未提供既有干员增益目录。" }),
    el(
      "div",
      { className: "form-stack", style: "margin-top:10px;" },
      ...(form.entry.char_buffs || []).map((item, idx) => {
        const meta = charBuffCatalog.find((b) => b.id === item.id || b.name === item.id);
        return el(
          "div",
          { className: "operator-card" },
          el(
            "div",
            { className: "operator-card-head", style: "margin-bottom:4px;" },
            el("span", { className: "effect-name", text: meta ? meta.name : item.id }),
            el("button", {
              type: "button",
              className: "btn btn-sm btn-ghost",
              text: "移除",
              onClick: () => {
                form.entry.char_buffs.splice(idx, 1);
                onFormChange();
              },
            })
          ),
          meta?.description
            ? el("div", { className: "muted", text: meta.description })
            : null,
          renderOperatorCheckboxes(form, operatorsCatalog, item.operators || [], (opId, checked) => {
            const cur = item.operators || [];
            item.operators = checked
              ? [...new Set([...cur, opId])]
              : cur.filter((id) => id !== opId);
            onFormChange();
          })
        );
      })
    )
  );

  // 藏品随机目标：从已携带的随机目标藏品中选择 + 勾选参战干员
  const heldRandomRelics = form.relics
    .map((r) => (relicsCatalog || []).find((m) => m.id === r.id || m.name === r.id))
    .filter((m) => m && m.inputs?.random_target);
  const uniqueRandomRelics = Array.from(
    new Map(heldRandomRelics.map((m) => [m.id, m])).values()
  );

  const randomTargetsWrap = el(
    "div",
    { className: "sub-card", dataset: { specPath: "/entry/random_targets" } },
    el("div", { className: "sub-card-title", text: "藏品随机目标（指定随机效果命中的干员）" }),
    uniqueRandomRelics.length === 0
      ? el("div", {
          className: "muted",
          text: "当前携带的藏品中没有需要指定随机目标的条目。",
        })
      : el(
          "div",
          { className: "chip-list" },
          uniqueRandomRelics.map((relic) => {
            const exists = (form.entry.random_targets || []).some(
              (t) => t.relic_id === relic.id
            );
            return el("button", {
              type: "button",
              className: `btn btn-sm ${exists ? "btn-secondary" : ""}`,
              disabled: exists,
              text: exists ? `已配置：${relic.name}` : `+ 指定「${relic.name}」目标`,
              onClick: () => {
                form.entry.random_targets.push({ relic_id: relic.id, operators: [] });
                onFormChange();
              },
            });
          })
        ),
    el(
      "div",
      { className: "form-stack", style: "margin-top:10px;" },
      ...(form.entry.random_targets || []).map((item, idx) => {
        const meta = (relicsCatalog || []).find(
          (r) => r.id === item.relic_id || r.name === item.relic_id
        );
        return el(
          "div",
          { className: "operator-card" },
          el(
            "div",
            { className: "operator-card-head", style: "margin-bottom:4px;" },
            el("span", { className: "effect-name", text: meta ? meta.name : item.relic_id }),
            el("button", {
              type: "button",
              className: "btn btn-sm btn-ghost",
              text: "移除",
              onClick: () => {
                form.entry.random_targets.splice(idx, 1);
                onFormChange();
              },
            })
          ),
          meta?.description
            ? el("div", { className: "muted", text: meta.description })
            : null,
          renderOperatorCheckboxes(form, operatorsCatalog, item.operators || [], (opId, checked) => {
            const cur = item.operators || [];
            item.operators = checked
              ? [...new Set([...cur, opId])]
              : cur.filter((id) => id !== opId);
            onFormChange();
          })
        );
      })
    )
  );

  accordion.append(
    makeDetails(
      "entry",
      "入场状态与干员绑定",
      [entryGrid, buffsWrap, randomTargetsWrap],
      openAccordions,
      onToggleAccordion
    )
  );

  container.append(accordion);
}
