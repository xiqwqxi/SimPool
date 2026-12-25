import { clear, el } from "./dom.js";

function variantDisplayInfo(group, altVariant) {
  const sample = group.entries.find((e) => e.variant === altVariant);
  const requiredRelic = sample?.required_relic || null;
  if (altVariant === "unstable_constant") {
    return {
      label: sample?.name || "失恒常量",
      hint: "5 层结局 BOSS 变体地图，勾选即切换。",
      requiredRelic: null,
    };
  }
  if (requiredRelic) {
    const rName = requiredRelic.name || requiredRelic.id;
    if (altVariant === "afterglow") {
      return {
        label: `Afterglow 异化（需携带「${rName}」）`,
        hint: `原版中由结局藏品「${rName}」触发替换。`,
        requiredRelic,
      };
    }
    return {
      label: `${sample?.name || group.name} · 藏品变体（需携带「${rName}」）`,
      hint: `原版中由结局藏品「${rName}」触发替换。`,
      requiredRelic,
    };
  }
  if (altVariant === "afterglow") {
    return {
      label: "Afterglow 变体（DLC1 改版图）",
      hint: "DLC1 扩展新增的改版地图，无需特定藏品。",
      requiredRelic: null,
    };
  }
  const suffixMatch = /_([a-z])$/i.exec(altVariant);
  if (suffixMatch) {
    const letter = suffixMatch[1].toUpperCase();
    return {
      label: `版本 ${letter}（同事件不同阶段配置）`,
      hint: `同事件名下的另一阶段/难度配置（${sample?.stage_id || altVariant}）。`,
      requiredRelic: null,
    };
  }
  const title =
    sample?.name && sample.name !== group.name
      ? sample.name
      : `${group.name} 变体 (${altVariant})`;
  return {
    label: title,
    hint: `同关卡组下的另一张变体地图（${sample?.stage_id || altVariant}）。`,
    requiredRelic: null,
  };
}

function groupStages(stages) {
  const map = new Map();
  for (const s of stages || []) {
    const key = s.group_id || s.name || s.stage_id;
    if (!map.has(key)) {
      map.set(key, {
        key,
        name: s.name || s.stage_id,
        code: s.code || "",
        entries: [],
      });
    }
    map.get(key).entries.push(s);
  }
  return Array.from(map.values());
}

function pickGroupDefaultEntry(group) {
  return (
    group.entries.find(
      (e) =>
        (e.difficulty || "normal") === "normal" &&
        (e.variant || "original") === "original"
    ) || group.entries[0]
  );
}

function findSelectedGroup(groups, selectedStageId) {
  if (!selectedStageId) return null;
  return groups.find((g) => g.entries.some((e) => e.stage_id === selectedStageId)) || null;
}

export function renderTopicSwitcher(container, { topics, currentTopicId, onChangeTopic }) {
  clear(container);
  if (!topics || topics.length === 0) return;
  const select = el(
    "select",
    {
      className: "compact-select",
      "aria-label": "选择集成战略主题",
      onChange: (e) => onChangeTopic(e.target.value),
    },
    topics.map((t) =>
      el("option", {
        value: t.id,
        selected: t.id === currentTopicId,
        text: t.name,
      })
    )
  );
  container.append(select);
}

function renderStageList(ui, ctx) {
  const { stages, filterText, selectedStageId, onSelectStage } = ctx;
  const groups = groupStages(stages);
  const query = (filterText || "").trim().toLowerCase();
  const filtered = groups.filter((g) => {
    if (!query) return true;
    const ids = g.entries.map((e) => e.stage_id).join(" ");
    const hay = `${g.name} ${g.code} ${ids}`.toLowerCase();
    return hay.includes(query);
  });

  const selectedEntry = (stages || []).find((s) => s.stage_id === selectedStageId);

  clear(ui.statusRow);
  ui.statusRow.append(
    el("span", {
      className: "muted",
      text: `共 ${filtered.length} / ${groups.length} 关`,
    }),
    selectedEntry
      ? el("span", {
          className: "badge badge-info",
          text: `已选：${selectedEntry.name || selectedStageId}`,
          title: selectedStageId,
        })
      : el("span", { className: "muted", text: "请选择一个关卡" })
  );

  clear(ui.listBox);
  if (filtered.length === 0) {
    ui.listBox.append(el("div", { className: "empty-note", text: "无匹配关卡" }));
    return;
  }

  for (const group of filtered.slice(0, 160)) {
    const isSelected = group.entries.some((e) => e.stage_id === selectedStageId);
    const hasEmergency = group.entries.some((e) => e.difficulty === "emergency");
    const altVariants = [
      ...new Set(
        group.entries
          .map((e) => e.variant)
          .filter((v) => v && v !== "original")
      ),
    ];
    const tags = [];
    if (group.code) tags.push(group.code);
    if (hasEmergency) tags.push("含紧急");
    for (const v of altVariants) {
      if (v === "afterglow") tags.push("含 Afterglow");
      else if (v === "unstable_constant") tags.push("含失恒常量");
      else tags.push("含变体");
    }

    ui.listBox.append(
      el(
        "button",
        {
          type: "button",
          className: `pick-item${isSelected ? " is-selected" : ""}`,
          "aria-selected": isSelected ? "true" : "false",
          title: group.entries.map((e) => e.stage_id).join(", "),
          onClick: () => {
            if (isSelected) return;
            const target = pickGroupDefaultEntry(group);
            if (target) onSelectStage(target.stage_id);
          },
        },
        el("span", { className: "pick-item-title", text: group.name }),
        el("span", {
          className: "pick-item-meta",
          text: tags.length ? tags.join(" · ") : group.entries[0]?.stage_id || "",
        })
      )
    );
  }
}

function buildExclusiveGroupNumbers(boxCandidates) {
  const groupKeys = [];
  for (const cand of boxCandidates) {
    if (cand.exclusive_group != null && !groupKeys.includes(cand.exclusive_group)) {
      groupKeys.push(cand.exclusive_group);
    }
  }
  groupKeys.sort();
  return new Map(groupKeys.map((key, idx) => [key, idx + 1]));
}

function renderMiniMap(mapPreview, boxCandidates, groupNumbers, isBoxSelected, toggleBox) {
  if (!mapPreview || !Array.isArray(mapPreview.grid) || mapPreview.rows <= 0) {
    return null;
  }
  const { rows, cols, grid } = mapPreview;
  const candByPos = new Map();
  for (const cand of boxCandidates) {
    const posKey = `${cand.row},${cand.col}`;
    if (!candByPos.has(posKey)) candByPos.set(posKey, []);
    candByPos.get(posKey).push(cand);
  }

  const mapGrid = el("div", {
    className: "mini-map-grid",
    style: `grid-template-columns: repeat(${cols}, 24px);`,
    "aria-label": "地图宝箱位置预览",
  });

  // mapData.map 按屏幕从上到下存储（grid[0] 为顶行），逻辑坐标 row=0 在底行
  for (let displayRow = 0; displayRow < rows; displayRow++) {
    const logicalRow = rows - 1 - displayRow;
    const line = grid[displayRow] || "";
    for (let c = 0; c < cols; c++) {
      const code = line[c] || "X";
      const cands = candByPos.get(`${logicalRow},${c}`);
      if (cands && cands.length > 0) {
        const selectedCand = cands.find(isBoxSelected);
        const primary = selectedCand || cands[0];
        const selected = Boolean(selectedCand);
        const groupNo =
          primary.exclusive_group != null
            ? groupNumbers.get(primary.exclusive_group)
            : null;
        const label = groupNo != null ? String(groupNo) : "箱";
        mapGrid.append(
          el("button", {
            type: "button",
            className: `map-tile map-tile-${code} is-box${selected ? " is-box-selected" : ""}`,
            title: `${primary.type_name || primary.type} (${logicalRow}, ${c})${groupNo != null ? ` · 互斥组 ${groupNo}` : ""} — 点击切换`,
            text: label,
            onClick: () => toggleBox(primary),
          })
        );
      } else {
        const tileText = code === "S" ? "红" : code === "E" ? "蓝" : "";
        mapGrid.append(
          el("span", {
            className: `map-tile map-tile-${code}`,
            title: `(${logicalRow}, ${c})`,
            text: tileText,
          })
        );
      }
    }
  }

  const legend = el(
    "div",
    { className: "map-legend" },
    el(
      "span",
      { className: "map-legend-item" },
      el("span", { className: "map-legend-swatch map-tile-S" }),
      "红门"
    ),
    el(
      "span",
      { className: "map-legend-item" },
      el("span", { className: "map-legend-swatch map-tile-E" }),
      "蓝门"
    ),
    el(
      "span",
      { className: "map-legend-item" },
      el("span", { className: "map-legend-swatch map-tile-R" }),
      "地面"
    ),
    el(
      "span",
      { className: "map-legend-item" },
      el("span", { className: "map-legend-swatch map-tile-W" }),
      "高台"
    ),
    el(
      "span",
      { className: "map-legend-item" },
      el("span", { className: "map-legend-swatch is-box" }),
      "可选宝箱（点击切换）"
    ),
    el(
      "span",
      { className: "map-legend-item" },
      el("span", { className: "map-legend-swatch is-box is-box-selected" }),
      "已选宝箱"
    )
  );

  return el("div", { className: "mini-map-wrap" }, mapGrid, legend);
}

function renderStageDetails(ui, ctx) {
  clear(ui.detailBox);
  const {
    stages,
    relicsCatalog,
    selectedStageId,
    stageDetail,
    stageLoading,
    form,
    onSelectStage,
    onAddRelicById,
    onFormChange,
  } = ctx;
  if (!selectedStageId) return;

  const groups = groupStages(stages);
  const group = findSelectedGroup(groups, selectedStageId);
  const currentEntry = (stages || []).find((s) => s.stage_id === selectedStageId);

  // 模式勾选栏（紧急 / Afterglow / 变体 / 追猎）
  const modeChecks = [];
  const bindingNotices = [];
  if (group && currentEntry) {
    const curDiff = currentEntry.difficulty || "normal";
    const curVariant = currentEntry.variant || "original";

    const hasEmergency = group.entries.some((e) => e.difficulty === "emergency");
    const hasNormal = group.entries.some((e) => (e.difficulty || "normal") === "normal");
    if (hasEmergency && hasNormal) {
      modeChecks.push(
        el(
          "label",
          { className: "check-row" },
          el("input", {
            type: "checkbox",
            checked: curDiff === "emergency",
            onChange: (e) => {
              const targetDiff = e.target.checked ? "emergency" : "normal";
              const match =
                group.entries.find(
                  (row) =>
                    (row.difficulty || "normal") === targetDiff &&
                    (row.variant || "original") === curVariant
                ) ||
                group.entries.find((row) => (row.difficulty || "normal") === targetDiff);
              if (match && match.stage_id !== selectedStageId) {
                onSelectStage(match.stage_id);
              }
            },
          }),
          el("span", { text: "紧急作战" })
        )
      );
    }

    const altVariants = [
      ...new Set(
        group.entries
          .map((e) => e.variant)
          .filter((v) => v && v !== "original")
      ),
    ];
    for (const altVariant of altVariants) {
      const info = variantDisplayInfo(group, altVariant);
      modeChecks.push(
        el(
          "label",
          { className: "check-row", title: info.hint },
          el("input", {
            type: "checkbox",
            checked: curVariant === altVariant,
            onChange: (e) => {
              const targetVariant = e.target.checked ? altVariant : "original";
              const match =
                group.entries.find(
                  (row) =>
                    (row.variant || "original") === targetVariant &&
                    (row.difficulty || "normal") === curDiff
                ) ||
                group.entries.find((row) => (row.variant || "original") === targetVariant);
              if (match && match.stage_id !== selectedStageId) {
                onSelectStage(match.stage_id);
              }
            },
          }),
          el("span", { text: info.label })
        )
      );

      if (info.requiredRelic) {
        const relicId = info.requiredRelic.id;
        const relicName = info.requiredRelic.name || relicId;
        const hasRelic = form.relics.some(
          (r) => r.id === relicId || r.id === relicName
        );
        if (curVariant === altVariant && !hasRelic) {
          bindingNotices.push(
            el(
              "div",
              {
                className: "diag-item is-warn row-inline",
                style: "justify-content:space-between;margin-top:8px;",
              },
              el("span", {
                text: `已选「${info.label}」，但尚未携带「${relicName}」，实际进战会被原版逻辑切回基础关。`,
              }),
              el("button", {
                type: "button",
                className: "btn btn-sm btn-secondary",
                text: `+ 一键添加「${relicName}」`,
                onClick: () => onAddRelicById && onAddRelicById(relicId),
              })
            )
          );
        } else if (curVariant !== altVariant && hasRelic) {
          const match =
            group.entries.find(
              (row) =>
                (row.variant || "original") === altVariant &&
                (row.difficulty || "normal") === curDiff
            ) ||
            group.entries.find((row) => (row.variant || "original") === altVariant);
          bindingNotices.push(
            el(
              "div",
              {
                className: "info-note row-inline",
                style: "justify-content:space-between;margin-top:8px;",
              },
              el("span", {
                text: `你已携带「${relicName}」，实际进战将自动进入变体地图。`,
              }),
              match
                ? el("button", {
                    type: "button",
                    className: "btn btn-sm btn-ghost",
                    text: "切换到变体预览",
                    onClick: () => onSelectStage(match.stage_id),
                  })
                : null
            )
          );
        }
      }
    }
  }

  if (stageDetail?.hints?.has_hunting_variant) {
    modeChecks.push(
      el(
        "label",
        { className: "check-row", dataset: { specPath: "/topic/is_hunting" } },
        el("input", {
          type: "checkbox",
          checked: Boolean(form.topic.is_hunting),
          onChange: (e) => {
            form.topic.is_hunting = e.target.checked;
            onFormChange();
          },
        }),
        el("span", { text: "追猎" })
      )
    );
  }

  if (modeChecks.length > 0 || bindingNotices.length > 0) {
    ui.detailBox.append(
      el(
        "div",
        { className: "sub-card" },
        el("div", { className: "sub-card-title", text: "本关模式" }),
        el("div", { className: "row-inline", style: "gap:16px;" }, ...modeChecks),
        ...bindingNotices
      )
    );
  }

  if (stageLoading) {
    ui.detailBox.append(
      el("div", {
        className: "sub-card muted",
        text: "正在加载单关详情（地图宝箱与随机特殊敌人）…",
      })
    );
    return;
  }
  if (!stageDetail) return;

  const boxCandidates = stageDetail.box_candidates || [];
  const specialEvents = (stageDetail.events || []).filter((ev) => Boolean(ev.special));

  if (boxCandidates.length === 0 && specialEvents.length === 0) {
    ui.detailBox.append(
      el("div", {
        className: "sub-card muted",
        text: "本关无可选地图宝箱或随机特殊敌人事件。",
      })
    );
    return;
  }

  const card = el(
    "div",
    { className: "sub-card" },
    el("div", { className: "sub-card-title", text: "地图宝箱与随机特殊敌人" })
  );

  if (boxCandidates.length > 0) {
    const isBoxSelected = (cand) =>
      form.boxLayout.some(
        (b) => b.type === cand.type && Number(b.row) === cand.row && Number(b.col) === cand.col
      );

    const toggleBox = (cand) => {
      if (isBoxSelected(cand)) {
        form.boxLayout = form.boxLayout.filter(
          (b) =>
            !(b.type === cand.type && Number(b.row) === cand.row && Number(b.col) === cand.col)
        );
      } else {
        const groupMap = new Map(
          boxCandidates.map((c) => [`${c.type}:${c.row}:${c.col}`, c.exclusive_group ?? null])
        );
        const targetGroup = cand.exclusive_group ?? null;
        form.boxLayout = form.boxLayout.filter((b) => {
          if (Number(b.row) === cand.row && Number(b.col) === cand.col) return false;
          if (targetGroup !== null) {
            const existingGroup = groupMap.get(`${b.type}:${b.row}:${b.col}`) ?? null;
            if (existingGroup === targetGroup) return false;
          }
          return true;
        });
        form.boxLayout.push({ type: cand.type, row: cand.row, col: cand.col });
      }
      onFormChange();
    };

    const boxHeader = el(
      "div",
      { className: "row-inline", style: "justify-content:space-between;margin-top:4px;" },
      el("span", {
        className: "muted",
        text: `地图宝箱（已选 ${form.boxLayout.length} / ${boxCandidates.length}，同格或同互斥组自动替换）`,
      }),
      form.boxLayout.length > 0
        ? el("button", {
            type: "button",
            className: "btn btn-sm btn-ghost",
            text: "清空宝箱",
            onClick: () => {
              form.boxLayout = [];
              onFormChange();
            },
          })
        : null
    );

    const groupNumbers = buildExclusiveGroupNumbers(boxCandidates);
    const miniMap = renderMiniMap(
      stageDetail.map_preview,
      boxCandidates,
      groupNumbers,
      isBoxSelected,
      toggleBox
    );

    // 按互斥组规整分行展示
    const groupedBoxes = new Map();
    const freeBoxes = [];
    for (const cand of boxCandidates) {
      if (cand.exclusive_group != null) {
        if (!groupedBoxes.has(cand.exclusive_group)) {
          groupedBoxes.set(cand.exclusive_group, []);
        }
        groupedBoxes.get(cand.exclusive_group).push(cand);
      } else {
        freeBoxes.push(cand);
      }
    }

    const sortBoxes = (rows) =>
      [...rows].sort(
        (a, b) =>
          (a.type_name || a.type).localeCompare(b.type_name || b.type, "zh-CN") ||
          a.row - b.row ||
          a.col - b.col
      );

    const renderBoxRow = (title, rows) =>
      el(
        "div",
        { className: "box-group-row" },
        el("div", { className: "box-group-label", text: title }),
        el(
          "div",
          { className: "chip-list", style: "margin-top:4px;" },
          sortBoxes(rows).map((cand) =>
            el(
              "label",
              { className: "chip check-row" },
              el("input", {
                type: "checkbox",
                checked: isBoxSelected(cand),
                onChange: () => toggleBox(cand),
              }),
              el("span", {
                text: `${cand.type_name || cand.type} (${cand.row}, ${cand.col})`,
              })
            )
          )
        )
      );

    const boxGroupsWrap = el("div", { className: "form-stack", style: "margin-top:8px;" });
    for (const [groupKey, groupNo] of groupNumbers.entries()) {
      boxGroupsWrap.append(
        renderBoxRow(`互斥组 ${groupNo}（至多选 1 个）`, groupedBoxes.get(groupKey) || [])
      );
    }
    if (freeBoxes.length > 0) {
      boxGroupsWrap.append(renderBoxRow("可自由多选", freeBoxes));
    }

    card.append(
      el("div", { dataset: { specPath: "/box_layout" } }, boxHeader, miniMap, boxGroupsWrap)
    );
  }

  if (specialEvents.length > 0) {
    const allIds = specialEvents.map((ev) => ev.id);
    const evHeader = el(
      "div",
      { className: "row-inline", style: "justify-content:space-between;margin-top:12px;" },
      el("span", {
        className: "muted",
        text: `随机特殊敌人事件（已选 ${form.specialEnemies.length} / ${specialEvents.length}）`,
      }),
      el(
        "div",
        { className: "row-inline" },
        el("button", {
          type: "button",
          className: "btn btn-sm btn-ghost",
          text: "全选",
          onClick: () => {
            form.specialEnemies = [...new Set(allIds)];
            onFormChange();
          },
        }),
        el("button", {
          type: "button",
          className: "btn btn-sm btn-ghost",
          text: "清空",
          onClick: () => {
            form.specialEnemies = [];
            onFormChange();
          },
        })
      )
    );

    const checks = el(
      "div",
      { className: "chip-list" },
      specialEvents.map((ev) => {
        const eventId = ev.id;
        const label = `${ev.enemy_name || ev.enemy_id || eventId} (${eventId})`;
        const active = form.specialEnemies.includes(eventId);
        return el(
          "label",
          { className: "chip check-row" },
          el("input", {
            type: "checkbox",
            checked: active,
            onChange: (e) => {
              if (e.target.checked) {
                if (!form.specialEnemies.includes(eventId)) {
                  form.specialEnemies.push(eventId);
                }
              } else {
                form.specialEnemies = form.specialEnemies.filter((k) => k !== eventId);
              }
              onFormChange();
            },
          }),
          el("span", { text: label })
        );
      })
    );

    card.append(
      el("div", { dataset: { specPath: "/special_enemies" } }, evHeader, checks)
    );
  }

  ui.detailBox.append(card);
}

export function renderStagePicker(container, ctx) {
  let ui = container._stageUi;
  if (!ui) {
    let composing = false;
    const searchInput = el("input", {
      type: "search",
      placeholder: "搜索关卡名称或编号，如 猎犬病原 / ro6_n_1_2",
      "aria-label": "搜索关卡",
      dataset: { specPath: "/stage" },
    });
    const statusRow = el("div", {
      className: "row-inline",
      style: "margin-bottom:6px;justify-content:space-between;",
    });
    const listBox = el("div", {
      className: "pick-list",
      role: "listbox",
      "aria-label": "关卡列表",
    });
    const detailBox = el("div");

    ui = { searchInput, statusRow, listBox, detailBox, latestCtx: ctx };
    container._stageUi = ui;

    const applyFilter = () => {
      ui.latestCtx.onFilterChange(searchInput.value);
      renderStageList(ui, { ...ui.latestCtx, filterText: searchInput.value });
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
      el("div", { className: "search-row" }, searchInput),
      statusRow,
      listBox,
      detailBox
    );
  }

  ui.latestCtx = ctx;
  if (document.activeElement !== ui.searchInput && ui.searchInput.value !== (ctx.filterText || "")) {
    ui.searchInput.value = ctx.filterText || "";
  }
  renderStageList(ui, ctx);
  renderStageDetails(ui, ctx);
}
