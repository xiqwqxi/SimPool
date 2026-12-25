import { clear, el } from "./dom.js";

const STATE_META = {
  EnvironmentReady: { label: "就绪（可开战）", cls: "badge-ok" },
  Running: { label: "战斗中", cls: "badge-info" },
  Finished: { label: "结算清理中", cls: "badge-warn" },
  Preparing: { label: "资源准备中", cls: "badge-warn" },
  Starting: { label: "启动中", cls: "badge-warn" },
};

export function renderSessionBar(container, ctx) {
  clear(container);
  const {
    envStatus,
    activePid,
    sessionState,
    serveBusy,
    actionBusy,
    onOpenServeDialog,
    onSelectPid,
    onSessionAction,
  } = ctx;

  const sessions = envStatus?.sessions || [];
  if (sessions.length > 1) {
    const picker = el(
      "select",
      {
        className: "compact-select",
        "aria-label": "选择常驻 Player PID",
        onChange: (e) => onSelectPid(Number(e.target.value)),
      },
      sessions.map((s) =>
        el("option", {
          value: s.pid,
          selected: s.pid === activePid,
          text: `PID ${s.pid} (${s.topic_id || "未知主题"})`,
        })
      )
    );
    container.append(picker);
  }

  if (serveBusy) {
    container.append(
      el(
        "span",
        { className: "badge badge-warn" },
        el("span", { className: "dot" }),
        "正在启动常驻 Player…"
      )
    );
    return;
  }

  if (!activePid) {
    container.append(
      el(
        "span",
        { className: "badge" },
        el("span", { className: "dot" }),
        "未启动常驻窗口"
      ),
      el("button", {
        type: "button",
        className: "btn btn-primary",
        disabled: !envStatus?.material_version || !envStatus?.unity_ready,
        text: "启动常驻窗口",
        onClick: onOpenServeDialog,
      })
    );
    return;
  }

  const stateName = sessionState?.state_name || "Connecting";
  const meta = STATE_META[stateName] || {
    label: stateName,
    cls: "badge-warn",
  };
  const sessionNo =
    sessionState?.session != null ? ` · 第 ${sessionState.session} 场` : "";

  container.append(
    el(
      "span",
      { className: `badge ${meta.cls}` },
      el("span", { className: "dot" }),
      `PID ${activePid} · ${meta.label}${sessionNo}`
    )
  );

  if (stateName === "Running") {
    container.append(
      el("button", {
        type: "button",
        className: "btn btn-sm",
        disabled: actionBusy,
        text: "重开本场",
        onClick: () => onSessionAction("restart"),
      }),
      el("button", {
        type: "button",
        className: "btn btn-sm btn-danger",
        disabled: actionBusy,
        text: "结束本场",
        onClick: () => onSessionAction("end"),
      })
    );
  }

  container.append(
    el("button", {
      type: "button",
      className: "btn btn-sm btn-ghost",
      disabled: actionBusy,
      text: "退出窗口",
      onClick: () => onSessionAction("quit"),
    })
  );
}
