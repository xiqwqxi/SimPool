export const SEED_MAX = 2147483646;

export function isValidSeedValue(value) {
  if (value === "" || value == null) return false;
  const num = Number(value);
  return Number.isInteger(num) && num >= 0 && num <= SEED_MAX;
}

export function generateRandomSeed() {
  if (globalThis.crypto && typeof globalThis.crypto.getRandomValues === "function") {
    const buf = new Uint32Array(1);
    globalThis.crypto.getRandomValues(buf);
    return buf[0] % (SEED_MAX + 1);
  }
  return Math.floor(Math.random() * (SEED_MAX + 1));
}

export function createEmptyState(topicId = "rogue_6") {
  return {
    topicId,
    stageId: "",
    defaults: {
      elite: "max",
      level: "max",
      skill_level: 7,
      mastery: 0,
      module: null,
      trust: 200,
      potential: 1,
    },
    operators: [],
    emergencyCounts: {},
    squad: null,
    relics: [],
    topic: {},
    entry: {
      hp: 8,
      max_hp: 8,
      shield: 0,
      gold: 8,
      remain_population: 6,
      initial_cost: "",
      char_buffs: [],
      random_targets: [],
    },
    manualSeed: false,
    seed: "",
    boxLayout: [],
    specialEnemies: [],
  };
}

function cleanObject(obj) {
  if (Array.isArray(obj)) {
    return obj.map(cleanObject);
  }
  if (obj && typeof obj === "object") {
    const out = {};
    for (const [k, v] of Object.entries(obj)) {
      if (v === undefined || v === null || v === "") continue;
      if (Array.isArray(v) && v.length === 0) continue;
      if (typeof v === "object" && !Array.isArray(v)) {
        const cleaned = cleanObject(v);
        if (Object.keys(cleaned).length === 0) continue;
        out[k] = cleaned;
      } else {
        out[k] = v;
      }
    }
    return out;
  }
  return obj;
}

export function buildSpec(form) {
  const spec = {
    schema: "arkrogue-spec-v1",
    topic_id: form.topicId || "rogue_6",
    stage: form.stageId || "",
    operators: form.operators.map((op) => {
      const item = { id: op.id };
      if (op.template) item.template = op.template;
      if (op.skill != null && op.skill !== "") item.skill = Number(op.skill);
      if (op.elite !== "" && op.elite != null) {
        item.elite = op.elite === "max" ? "max" : Number(op.elite);
      }
      if (op.level !== "" && op.level != null) {
        item.level = op.level === "max" ? "max" : Number(op.level);
      }
      if (op.skill_level !== "" && op.skill_level != null) {
        item.skill_level = Number(op.skill_level);
      }
      if (op.mastery !== "" && op.mastery != null) {
        item.mastery = Number(op.mastery);
      }
      if (op.moduleMode === "none") {
        item.module = null;
      } else if (op.moduleMode === "max") {
        item.module = "max";
      } else if (op.moduleMode === "custom" && op.moduleId) {
        item.module = { id: op.moduleId, level: Number(op.moduleLevel || 1) };
      }
      if (op.trust !== "" && op.trust != null) item.trust = Number(op.trust);
      if (op.potential !== "" && op.potential != null) {
        item.potential = Number(op.potential);
      }
      return item;
    }),
  };

  const defaults = {};
  if (form.defaults.elite !== "" && form.defaults.elite != null) {
    defaults.elite =
      form.defaults.elite === "max" ? "max" : Number(form.defaults.elite);
  }
  if (form.defaults.level !== "" && form.defaults.level != null) {
    defaults.level =
      form.defaults.level === "max" ? "max" : Number(form.defaults.level);
  }
  if (form.defaults.skill_level !== "" && form.defaults.skill_level != null) {
    defaults.skill_level = Number(form.defaults.skill_level);
  }
  if (form.defaults.mastery !== "" && form.defaults.mastery != null) {
    defaults.mastery = Number(form.defaults.mastery);
  }
  if (form.defaults.module === "max") {
    defaults.module = "max";
  } else if (form.defaults.module === 0) {
    defaults.module = 0;
  }
  if (form.defaults.trust !== "" && form.defaults.trust != null) {
    defaults.trust = Number(form.defaults.trust);
  }
  if (form.defaults.potential !== "" && form.defaults.potential != null) {
    defaults.potential = Number(form.defaults.potential);
  }
  if (Object.keys(defaults).length > 0) {
    spec.defaults = defaults;
  }

  if (form.squad) {
    spec.squad = form.squad;
  }

  if (form.relics.length > 0) {
    spec.relics = form.relics.map((relic) =>
      relic.layer != null && relic.layer !== ""
        ? { id: relic.id, layer: Number(relic.layer) }
        : relic.id
    );
  }

  const emergency = [];
  for (const op of form.operators) {
    if (op.emergency) emergency.push(op.id);
  }
  if (emergency.length > 0) {
    spec.emergency_operators = emergency;
  }

  const topicCopy = structuredClone(form.topic || {});
  if (topicCopy.scraps) {
    const items = topicCopy.scraps.items || {};
    const nonEmptyItems = {};
    for (const [k, v] of Object.entries(items)) {
      const n = Number(v);
      if (Number.isInteger(n) && n >= 1) nonEmptyItems[k] = n;
    }
    const hasScraps =
      Object.keys(nonEmptyItems).length > 0 ||
      topicCopy.scraps.limit !== "" && topicCopy.scraps.limit != null ||
      topicCopy.scraps.value !== "" && topicCopy.scraps.value != null ||
      topicCopy.scraps.used_move_scrap === true;
    if (hasScraps) {
      topicCopy.scraps = {
        items: nonEmptyItems,
        limit: Number(topicCopy.scraps.limit || 0),
        value: Number(topicCopy.scraps.value || 0),
        ...(topicCopy.scraps.used_move_scrap ? { used_move_scrap: true } : {}),
      };
    } else {
      delete topicCopy.scraps;
    }
  }
  const cleanedTopic = cleanObject(topicCopy);
  if (Object.keys(cleanedTopic).length > 0) {
    spec.topic = cleanedTopic;
  }

  const entry = {};
  for (const key of ["hp", "max_hp", "shield", "gold", "remain_population", "initial_cost"]) {
    const val = form.entry[key];
    if (val !== "" && val != null && !Number.isNaN(Number(val))) {
      entry[key] = Number(val);
    }
  }
  const charBuffs = (form.entry.char_buffs || []).filter(
    (b) => b.id && Array.isArray(b.operators) && b.operators.length > 0
  );
  if (charBuffs.length > 0) entry.char_buffs = charBuffs;
  const randomTargets = (form.entry.random_targets || []).filter(
    (t) => t.relic_id && Array.isArray(t.operators) && t.operators.length > 0
  );
  if (randomTargets.length > 0) entry.random_targets = randomTargets;
  if (Object.keys(entry).length > 0) {
    spec.entry = entry;
  }

  if (form.manualSeed && isValidSeedValue(form.seed)) {
    spec.seed = Number(form.seed);
  }

  if (form.stageId && form.boxLayout.length > 0) {
    spec.box_layout = {
      stage_id: form.stageId,
      boxes: form.boxLayout.map((b) => ({
        type: b.type,
        row: Number(b.row),
        col: Number(b.col),
      })),
    };
  }

  if (form.stageId && form.specialEnemies.length > 0) {
    spec.special_enemies = {
      stage_id: form.stageId,
      events: [...new Set(form.specialEnemies)],
    };
  }

  return spec;
}

export function loadSpecIntoState(rawSpec) {
  if (!rawSpec || typeof rawSpec !== "object") {
    throw new Error("规格必须为 JSON 对象");
  }
  const state = createEmptyState(rawSpec.topic_id || "rogue_6");
  if (typeof rawSpec.stage === "string") {
    state.stageId = rawSpec.stage;
  } else if (rawSpec.stage && typeof rawSpec.stage === "object") {
    state.stageId = rawSpec.stage.id || "";
  }

  if (rawSpec.defaults && typeof rawSpec.defaults === "object") {
    state.defaults = {
      elite: rawSpec.defaults.elite ?? "max",
      level: rawSpec.defaults.level ?? "max",
      skill_level: rawSpec.defaults.skill_level ?? 7,
      mastery: rawSpec.defaults.mastery ?? 0,
      module: rawSpec.defaults.module ?? null,
      trust: rawSpec.defaults.trust ?? 200,
      potential: rawSpec.defaults.potential ?? 1,
    };
  }

  const emergencyBudget = new Map();
  for (const id of rawSpec.emergency_operators || []) {
    emergencyBudget.set(id, (emergencyBudget.get(id) || 0) + 1);
  }

  state.operators = (rawSpec.operators || []).map((entry) => {
    const obj = typeof entry === "string" ? { id: entry } : { ...entry };
    const id = obj.id || "";
    const remaining = emergencyBudget.get(id) || 0;
    const emergency = remaining > 0;
    if (emergency) emergencyBudget.set(id, remaining - 1);

    let moduleMode = "default";
    let moduleId = "";
    let moduleLevel = 1;
    if (obj.module === null || obj.module === 0) {
      moduleMode = "none";
    } else if (obj.module === "max") {
      moduleMode = "max";
    } else if (obj.module && typeof obj.module === "object") {
      moduleMode = "custom";
      moduleId = obj.module.id || "";
      moduleLevel = obj.module.level ?? 1;
    }

    return {
      uid: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()),
      id,
      template: obj.template || "",
      skill: obj.skill ?? "",
      elite: obj.elite ?? "",
      level: obj.level ?? "",
      skill_level: obj.skill_level ?? "",
      mastery: obj.mastery ?? "",
      moduleMode,
      moduleId,
      moduleLevel,
      trust: obj.trust ?? "",
      potential: obj.potential ?? "",
      emergency,
    };
  });

  if (typeof rawSpec.squad === "string") {
    state.squad = rawSpec.squad;
  } else if (rawSpec.squad && typeof rawSpec.squad === "object") {
    state.squad = rawSpec.squad.id || null;
  }

  state.relics = (rawSpec.relics || []).map((item) => {
    if (typeof item === "string") {
      return { id: item, layer: "" };
    }
    return { id: item.id || "", layer: item.layer ?? "" };
  });

  state.topic = rawSpec.topic ? structuredClone(rawSpec.topic) : {};

  if (rawSpec.entry && typeof rawSpec.entry === "object") {
    state.entry = {
      hp: rawSpec.entry.hp ?? 8,
      max_hp: rawSpec.entry.max_hp ?? 8,
      shield: rawSpec.entry.shield ?? 0,
      gold: rawSpec.entry.gold ?? 8,
      remain_population: rawSpec.entry.remain_population ?? 6,
      initial_cost: rawSpec.entry.initial_cost ?? "",
      char_buffs: Array.isArray(rawSpec.entry.char_buffs)
        ? structuredClone(rawSpec.entry.char_buffs)
        : [],
      random_targets: Array.isArray(rawSpec.entry.random_targets)
        ? structuredClone(rawSpec.entry.random_targets)
        : [],
    };
  }

  if (rawSpec.seed != null && rawSpec.seed !== "") {
    state.manualSeed = true;
    state.seed = rawSpec.seed;
  } else {
    state.manualSeed = false;
    state.seed = "";
  }
  state.boxLayout =
    rawSpec.box_layout && Array.isArray(rawSpec.box_layout.boxes)
      ? structuredClone(rawSpec.box_layout.boxes)
      : [];
  state.specialEnemies =
    rawSpec.special_enemies && Array.isArray(rawSpec.special_enemies.events)
      ? [...rawSpec.special_enemies.events]
      : [];

  return state;
}
