// Included inside ManagedFrame::State. Only the live experimental scene can
// own these object references. Never serialize a Unity handle or a pool slot.
struct ShotPool {
    RootHandle pool, used, free, spares;
    int used_count, free_count;
};
struct Shot {
    RootHandle projectile, game_object, transform, parent;
    native::Vector3 scale;
    std::size_t pool_index;
};
std::vector<ShotPool> shot_pools;
std::vector<Shot> shots;
std::unordered_set<RootHandle> pool_arrays;
std::size_t returned{}, reactivated{};

bool PoolPredicate(Object* receiver, const char* name, Object* object) {
    std::array<void*, 1> args{object};
    auto* result = rt.Call(receiver, name, args);
    if (!result || rt.GetObjectClass(result) != rt.FindClass("System", "Boolean", "mscorlib"))
        throw std::runtime_error("Unexpected projectile pool result");
    bool value;
    std::memcpy(&value, rt.Unbox(result), sizeof(value));
    return value;
}

Object* ShotOwner(Object* go) {
    auto* manager = rt.GetStaticField<Object*>(
        rt.FindClass("Torappu.ObjectPool", "PoolManager"), "s_instance");
    auto* map = rt.GetField<Object*>(manager, "m_instanceIdToPoolMap");
    auto* get = rt.FindMethod(rt.GetObjectClass(map), "get_Item", 1);
    if (rt.ParameterClass(get, 0) != rt.FindClass("System", "Int32", "mscorlib"))
        throw std::runtime_error("Unsupported projectile pool lookup");
    auto id = Getter<std::int32_t>(go, "GetInstanceID");
    std::array<void*, 1> args{&id};
    auto* pool = rt.Call(map, get, args);
    if (!pool || rt.GetObjectClass(pool) != rt.FindClass("Torappu.ObjectPool", "GameObjectPool"))
        throw std::runtime_error("Missing projectile pool");
    return pool;
}

std::size_t RememberShotPool(Object* pool) {
    for (std::size_t i = 0; i < shot_pools.size(); ++i)
        if (Target(shot_pools[i].pool) == pool) return i;
    auto* used = rt.GetField<Object*>(pool, "m_usingObjs");
    auto* free = rt.GetField<Object*>(pool, "m_unusedObjs");
    auto* items = rt.GetField<Object*>(free, "_items");
    if (!used || !items || rt.GetField<Object*>(pool, "m_pendingObjsToAutoReuse") ||
        rt.ArrayElementClass(rt.GetObjectClass(items)) !=
            rt.FindClass("UnityEngine", "GameObject", "UnityEngine.CoreModule"))
        throw std::runtime_error("Unsupported projectile pool layout or automatic reuse");
    const int n = Getter<int>(used, "get_Count");
    const int m = Getter<int>(free, "get_Count");
    if (n < 0 || n > 2048 || m < 0 || m > 2048 - n || n + m == 0)
        throw std::runtime_error("Unexpected projectile pool size");
    // Capture both the HashSet and List, including order, so a saved live
    // projectile cannot simultaneously be offered as the next spare.
    auto* spares = rt.Call(free, "ToArray");
    if (rt.ArrayLength(spares) != static_cast<std::size_t>(m))
        throw std::runtime_error("Inconsistent projectile pool inventory");
    shot_pools.push_back({Hold(pool), Hold(used), Hold(free), Hold(spares), n, m});
    pool_arrays.insert(Hold(items));
    Follow(used);
    Follow(free);
    return shot_pools.size() - 1;
}

// Projectiles created after the save can still be in flight at restore. A pool
// can have no active objects at the save, so following live attacks alone misses it.
RootHandle projectile_type{};
std::vector<RootHandle> pool_inventory;

void InspectSceneProjectiles(bool capture) {
    if (capture) {
        std::array<void*, 1> name{rt.NewString("Torappu.Battle.Projectile, Assembly-CSharp")};
        projectile_type = Hold(rt.CallStatic(
            rt.FindClass("System", "Type", "mscorlib"), "GetType", name));
    }
    if (!projectile_type) throw std::runtime_error("No projectile type in this scene");
    bool include_inactive = true;
    std::array<void*, 2> args{Target(projectile_type), &include_inactive};
    auto* all = rt.CallStatic(rt.FindClass("UnityEngine", "Object", "UnityEngine.CoreModule"),
                              "FindObjectsOfType", args);
    if (!all || rt.ArrayLength(all) > 4096)
        throw std::runtime_error("Unsupported projectile scene inventory");
    std::unordered_set<Object*> pending;
    if (!capture) {
        for (auto h : pool_inventory) pending.insert(Target(h));
        if (pending.size() != rt.ArrayLength(all))
            throw std::runtime_error("Projectile scene inventory changed size");
    }
    for (std::size_t i = 0; i < rt.ArrayLength(all); ++i) {
        auto* component = rt.ArrayGetValue(all, i);
        auto* go = rt.Call(component, "get_gameObject");
        if (capture) {
            if (!pending.insert(go).second)
                throw std::runtime_error("Ambiguous projectile on one object");
            RememberShotPool(ShotOwner(go));
            pool_inventory.push_back(Hold(go));
        } else if (!pending.erase(go)) {
            throw std::runtime_error("Projectile scene object was replaced");
        }
    }
}

void RememberShot(RootHandle projectile_handle, Object* transform) {
    auto* go = rt.Call(Target(projectile_handle), "get_gameObject");
    auto* parent = rt.Call(transform, "get_parent");
    const auto slot = RememberShotPool(ShotOwner(go));
    if (!parent || !Getter<bool>(go, "get_activeInHierarchy") ||
        !PoolPredicate(Target(shot_pools[slot].used), "Contains", go))
        throw std::runtime_error("Inactive projectile at the checkpoint");
    shots.push_back({projectile_handle, Hold(go), Hold(transform), Hold(parent),
                     Getter<native::Vector3>(transform, "get_localScale"), slot});
}

void RestoreShotPools() {
    returned = reactivated = 0;
    for (auto& p : shot_pools) {
        auto* pool = Target(p.pool);
        auto* used = Target(p.used);
        auto* free = Target(p.free);
        if (rt.GetField<Object*>(pool, "m_pendingObjsToAutoReuse") ||
            rt.GetField<Object*>(pool, "m_usingObjs") != used ||
            rt.GetField<Object*>(pool, "m_unusedObjs") != free ||
            Getter<int>(used, "get_Count") + Getter<int>(free, "get_Count") !=
                p.used_count + p.free_count)
            throw std::runtime_error("Projectile pool changed generation or capacity");
        auto* spares = Target(p.spares);
        for (std::size_t i = 0; i < rt.ArrayLength(spares); ++i) {
            auto* go = rt.ArrayGetValue(spares, i);
            const bool borrowed = PoolPredicate(used, "Contains", go);
            if (borrowed == PoolPredicate(free, "Contains", go))
                throw std::runtime_error("Projectile spare changed ownership");
            if (borrowed) {
                if (!PoolPredicate(pool, "Recycle", go))
                    throw std::runtime_error("Projectile pool refused return");
                ++returned;
            }
        }
    }
    // Run activation callbacks before copying the saved managed fields.
    // Otherwise they can overwrite restored timers and instance identities.
    for (auto& shot : shots) {
        auto* t = Target(shot.transform);
        auto* go = Target(shot.game_object);
        if (rt.Call(Target(shot.projectile), "get_transform") != t ||
            rt.Call(t, "get_gameObject") != go)
            throw std::runtime_error("Saved projectile was replaced");
        if (rt.Call(t, "get_parent") != Target(shot.parent)) {
            bool keep_world = false;
            std::array<void*, 2> args{Target(shot.parent), &keep_world};
            rt.Call(t, "SetParent", args);
        }
        auto scale = Getter<native::Vector3>(t, "get_localScale");
        if (std::memcmp(&scale, &shot.scale, sizeof(scale))) {
            std::array<void*, 1> args{&shot.scale};
            rt.Call(t, "set_localScale", args);
        }
        if (!Getter<bool>(go, "get_activeSelf")) {
            bool active = true;
            std::array<void*, 1> args{&active};
            rt.Call(go, "SetActive", args);
            ++reactivated;
        }
    }
}

void CheckShotPools() {
    std::unordered_set<Object*> inventory;
    for (auto h : pool_inventory) inventory.insert(Target(h));
    std::size_t active = 0;
    for (auto& p : shot_pools) {
        active += static_cast<std::size_t>(p.used_count);
        if (Getter<int>(Target(p.used), "get_Count") != p.used_count ||
            Getter<int>(Target(p.free), "get_Count") != p.free_count)
            throw std::runtime_error("Projectile inventory mismatch");
        // Counts alone do not prove that a recycled object will be borrowed
        // in the same order, or even that the two containers are disjoint.
        auto* items = rt.GetField<Object*>(Target(p.free), "_items");
        auto* spares = Target(p.spares);
        for (std::size_t i = 0; i < rt.ArrayLength(spares); ++i) {
            auto* go = rt.ArrayGetValue(spares, i);
            if (!go || !inventory.erase(go) || rt.ArrayGetValue(items, i) != go ||
                ShotOwner(go) != Target(p.pool) ||
                PoolPredicate(Target(p.used), "Contains", go))
                throw std::runtime_error("Projectile spare order or identity mismatch");
        }
    }
    if (active != shots.size() || inventory.size() != shots.size())
        throw std::runtime_error("Untracked active projectile in the scene");
    for (auto& shot : shots) {
        auto* go = Target(shot.game_object);
        const auto& p = shot_pools.at(shot.pool_index);
        if (!inventory.erase(go) || ShotOwner(go) != Target(p.pool) ||
            !PoolPredicate(Target(p.used), "Contains", go) ||
            PoolPredicate(Target(p.free), "Contains", go) ||
            rt.Call(Target(shot.transform), "get_parent") != Target(shot.parent) ||
            !Getter<bool>(go, "get_activeInHierarchy") ||
            !Getter<bool>(Target(shot.projectile), "get_isAlive"))
            throw std::runtime_error("Projectile was not restored to its owning scene");
    }
}
