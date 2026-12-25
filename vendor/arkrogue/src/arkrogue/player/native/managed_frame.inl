// Compiled with il2cpp.cpp to keep the public embedding API private.
#include <unordered_map>
#include <unordered_set>

namespace ark::il2cpp {

struct ManagedFrame::State {
    struct Cell {
        RootHandle owner;
        Field* field;
        RootHandle reference;
        std::size_t offset;
        std::size_t size;
        bool boxed;
    };
    struct Array {
        RootHandle target;
        RootHandle source;
        std::size_t count;
    };
    struct Pose {
        RootHandle unit;
        std::uint32_t uid;
        native::Vector3 position;
        native::Vector2 velocity;
        bool enemy;
    };
    std::vector<Pose> poses;
    struct Rotation { float x, y, z, w; };
    struct Flight {
        RootHandle transform;
        native::Vector3 position;
        Rotation rotation;
    };
    std::vector<Flight> flights;
    Class* projectile{};
    Class* character{};
    Class* enemy{};
    Runtime& rt;
    Runtime::Api& api;
    RootHandle controller{};
    std::vector<RootHandle> roots;
    std::unordered_map<Object*, RootHandle> index;
    std::unordered_map<Class*, std::vector<Runtime::InstanceField>> layouts;
    std::unordered_map<Class*, bool> plain;
    std::unordered_set<Object*> visited;
    std::vector<RootHandle> queue;
    std::vector<Array> arrays;
    std::vector<Cell> cells;
    std::vector<std::byte> bytes;
    const Method* array_copy{};
    std::size_t elements{}, skipped{}, largest{}, mixed{}, writes{};
    bool tainted = false;

    explicit State(Runtime& r) : rt(r), api(r.GetApi()) {}
    void Clear() {
        for (auto h : roots) rt.Unroot(h);
        roots.clear();
    }
    RootHandle Hold(Object* object) {
        if (!object) return 0;
        if (auto it = index.find(object); it != index.end()) return it->second;
        if (roots.size() >= 150000) throw std::runtime_error("Managed frame exceeded root budget");
        auto h = rt.Root(object);
        roots.push_back(h);
        index.emplace(object, h);
        return h;
    }
    Object* Target(RootHandle h) { return h ? rt.GetRoot(h) : nullptr; }

    const auto& Fields(Class* type) {
        auto [it, added] = layouts.try_emplace(type);
        if (added) it->second = rt.InstanceFields(type);
        return it->second;
    }
    bool Plain(Class* type) {
        if (!type || !api.class_is_valuetype(type)) return false;
        const auto kind = api.type_get_type(api.class_get_type(type));
        if (kind >= 2 && kind <= 13) return true;
        if (auto it = plain.find(type); it != plain.end()) return it->second;
        plain[type] = false;
        for (const auto& f : Fields(type)) if (!Plain(f.type)) return false;
        plain[type] = true;
        return true;
    }
    static bool Mutable(std::string_view name) {
        // Traverse gameplay logic, state machines, iterator frames and collections.
        // Never copy engine native objects, delegate internals, thread state or assets.
        return name.starts_with("Torappu.Battle.") ||
               name.starts_with("System.Collections.") ||
               name.starts_with("Torappu.ListDict") || name.starts_with("Torappu.ListSet") ||
               name.starts_with("Torappu.ObjectPtr") || name.starts_with("Torappu.EventPool") ||
               name.starts_with("Torappu.FixedEvent") || name.starts_with("Torappu.Random") ||
               name.starts_with("Torappu.Coroutine") || name.starts_with("Torappu.Timer") ||
               name.starts_with("Torappu.Periodic") || name.starts_with("Torappu.PrecisePeriodic") ||
               name.starts_with("Torappu.TickFunction") || name.starts_with("Torappu.PriorityQueue") ||
               name.starts_with("Torappu.TSRandom") || name.starts_with("Torappu.XORShiftRandom") ||
               name.starts_with("Torappu.HierachyStateMachine") || name.starts_with("Torappu.TypeStateMachine") ||
               name.starts_with("Torappu.EnumStateMachine") ||
               name.starts_with("Torappu.StateMachine") || name.starts_with("Torappu.Blackboard") ||
               name.starts_with("Torappu.BattleTween") || name == "System.Random" ||
               name == "Torappu.LegacyRandom" ||
               name.starts_with("Torappu.ObjectPool.ObjectPool`") ||
               name.starts_with("Torappu.DoubleBufferedList`") ||
               name.starts_with("Torappu.EnableStateWithKey") ||
               name.starts_with("Torappu.EnumIntDictionary`") ||
               name.starts_with("Torappu.EnumIntStructDictionary`") ||
               name.starts_with("Torappu.UnorderedArray`") ||
               name.find('.') == std::string_view::npos;
    }
    void Follow(Object* value) {
        if (!value || !visited.insert(value).second) return;
        auto* type = rt.GetObjectClass(value);
        if (api.class_is_valuetype(type)) {
            if (!Plain(type)) Embedded(value, type, 0);
            return;
        }
        const auto name = rt.ClassName(type);
        if (api.class_get_rank(type) || Mutable(name)) queue.push_back(Hold(value));
    }
    void Embedded(Object* box, Class* type, unsigned depth) {
        if (depth > 10) throw std::runtime_error("Managed value nesting limit");
        for (const auto& field : Fields(type)) {
            if (Plain(field.type)) continue;
            const auto kind = api.type_get_type(api.field_get_type(field.field));
            if (kind == 0x0f || kind == 0x1b || kind == 0x18 || kind == 0x19) continue;
            auto* ref = rt.GetFieldValue(box, field);
            if (!ref) continue;
            auto* actual = rt.GetObjectClass(ref);
            if (api.class_is_valuetype(actual)) {
                if (!Plain(actual)) Embedded(ref,actual,depth+1);
            } else Follow(ref);
        }
    }
    void Read(Object* owner, Field* f, void* dest) {
        if (owner) api.field_get_value(owner,f,dest);
        else api.field_static_get_value(f,dest);
    }
    void Remember(RootHandle h, Field* f, Class* type) {
        auto* owner = Target(h);
        const auto kind = api.type_get_type(api.field_get_type(f));
        if (kind == 0x0f || kind == 0x1b || kind == 0x18 || kind == 0x19) { ++skipped; return; }
        if (!api.class_is_valuetype(type)) {
            Object* object = nullptr;
            Read(owner,f,&object);
            cells.push_back({h,f,Hold(object),0,0,false});
            Follow(object);
            return;
        }
        const auto size = rt.ValueSize(type);
        if (!size || size > 65536) throw std::runtime_error("Unsupported managed value size");
        largest = (std::max)(largest,size);
        if (Plain(type)) {
            const auto offset = bytes.size();
            bytes.resize(offset+size);
            Read(owner,f,bytes.data()+offset);
            cells.push_back({h,f,0,offset,size,false});
        } else {
            // Keep mixed structs boxed and rooted, including every embedded reference.
            auto* box = api.field_get_value_object(f,owner);
            if (!box || rt.GetObjectClass(box)!=type) { ++skipped; return; }
            cells.push_back({h,f,Hold(box),0,size,true});
            ++mixed;
            Embedded(box,type,0);
        }
    }
    void RememberArray(RootHandle h, Object* obj, Class* type) {
        if (api.class_get_rank(type)!=1) { ++skipped; return; }
        const auto count = rt.ArrayLength(obj);
        if (!count) return;
        auto* element = rt.ArrayElementClass(type);
        if (!element) throw std::runtime_error("Unknown managed array element");
        if (rt.ClassName(element).starts_with("UnityEngine.") && !pool_arrays.contains(h)) {
            ++skipped;
            return;
        }
        if (count > 50000 || elements + count > 750000)
            throw std::runtime_error("Managed array budget exceeded: " + rt.ClassName(element));
        elements += count;
        auto* copy = rt.Call(obj,"Clone");
        if (!copy || rt.GetObjectClass(copy)!=type || rt.ArrayLength(copy)!=count)
            throw std::runtime_error("Managed array clone mismatch");
        arrays.push_back({h,Hold(copy),count});
        if (!Plain(element)) {
            for (std::size_t i=0; i<count; ++i) {
                auto* child = rt.ArrayGetValue(copy,i);
                if (!child) continue;
                if (api.class_is_valuetype(rt.GetObjectClass(child))) {
                    if (!Plain(rt.GetObjectClass(child))) Embedded(child,rt.GetObjectClass(child),0);
                } else Follow(child);
            }
        }
    }
    template<typename T>
    T Getter(Object* receiver, const char* name) {
        auto* box=rt.Call(receiver,name);
        if (!box || rt.ValueSize(rt.GetObjectClass(box))!=sizeof(T))
            throw std::runtime_error("Unexpected pose field layout");
        T result{};
        std::memcpy(&result,rt.Unbox(box),sizeof(T));
        return result;
    }
#include "managed_projectiles.inl"

    void RememberObject(RootHandle h) {
        auto* obj = Target(h);
        auto* type = rt.GetObjectClass(obj);
        if (api.class_get_rank(type)) { RememberArray(h,obj,type); return; }
        // Projectile movement also reads Unity transforms. The body may be a
        // separate child. Save parent first so world-space restoration is ordered.
        if (rt.IsInstance(obj,projectile) && Getter<bool>(obj,"get_isAlive")) {
            auto* node=rt.Call(obj,"get_transform");
            RememberShot(h, node);
            auto* body=rt.Call(obj,"get_bodyTransform");
            auto remember=[&](Object* t) {
                flights.push_back({Hold(t),Getter<native::Vector3>(t,"get_position"),
                                   Getter<Rotation>(t,"get_rotation")});
            };
            remember(node);
            if (body && body!=node) remember(body);
        }
        const bool hostile = rt.IsInstance(obj,enemy);
        if (hostile || rt.IsInstance(obj,character)) {
            const auto uid = rt.GetField<std::uint32_t>(obj,"<instanceUid>k__BackingField");
            if (uid && Getter<bool>(obj,hostile ? "get_isAlive":"get_alive")) {
                auto* transform=rt.Call(obj,"get_transform");
                auto pos=Getter<native::Vector3>(transform,"get_position");
                auto vel=hostile ? Getter<native::Vector2>(obj,"get_velocity") : native::Vector2{};
                poses.push_back({h,uid,pos,vel,hostile});
            }
        }
        for (const auto& field : Fields(type)) {
            auto* parent = api.field_get_parent(field.field);
            if (rt.ClassName(parent).starts_with("UnityEngine.")) continue;
            // Never traverse presentation, shared configuration or external bridges.
            const auto name = field.name;
            if (name=="_factory" || name=="m_logger" || name=="m_bgmManager" ||
                name=="m_levelData" || name=="m_predefines" || name=="m_mapData" ||
                name=="m_externalPluginHost" || name=="m_antiCheatChecker" ||
                name=="m_dialogController" || name=="m_operaController" ||
                name=="m_replayController" || name=="m_battleTweenMgr" ||
                name=="m_spineShaderManager" || name=="m_realPlayTime" ||
                name=="m_cameraEffects" || name=="m_skeletonAnimation") { ++skipped; continue; }
            Remember(h,field.field,field.type);
        }
    }
    // EventPoolBase recycles listener sets across entities. Rewinding only
    // the per-entity maps can offer a live listener set to a second attack.
    Field* unused_sets{};
    RootHandle callback_pool{};
    std::vector<RootHandle> spare_sets;
    void CheckCallbacks(bool capture) {
        Object* list = nullptr;
        Read(nullptr, unused_sets, &list);
        if (capture) callback_pool = Hold(list);
        if (!list || Target(callback_pool) != list)
            throw std::runtime_error("Event callback pool was replaced");
        const int count = Getter<int>(list, "get_Count");
        auto* items = rt.GetField<Object*>(list, "_items");
        if (!items || count < 0 || static_cast<std::size_t>(count) > rt.ArrayLength(items) ||
            (!capture && static_cast<std::size_t>(count) != spare_sets.size()))
            throw std::runtime_error("Invalid event callback inventory");
        std::unordered_set<Object*> seen;
        for (int i = 0; i < count; ++i) {
            auto* set = rt.ArrayGetValue(items, i);
            if (!set || !seen.insert(set).second ||
                rt.GetField<std::uint16_t>(set, "m_iterCounter") != 0)
                throw std::runtime_error("Invalid spare event callback set");
            auto* listeners = rt.GetField<Object*>(set, "m_internalSet");
            if (listeners && Getter<int>(listeners, "get_Count") != 0)
                throw std::runtime_error("Pooled event callbacks still registered");
            if (capture) spare_sets.push_back(Hold(set));
            else if (Target(spare_sets[i]) != set)
                throw std::runtime_error("Event callback reuse order changed");
        }
    }
    void RememberCallbacks(Class* controller_type) {
        auto* pool = rt.FieldClass(controller_type, "m_eventPool");
        unused_sets = rt.FindField(pool, "s_unusedSet");
        auto* list = rt.FieldClass(pool, "s_unusedSet");
        if (!(api.field_get_flags(unused_sets) & kStatic) ||
            rt.ClassName(list) != "System.Collections.Generic.List`1")
            throw std::runtime_error("Unsupported event callback pool layout");
        // Follow the list, backing array and spare sets through the same
        // managed graph as the live maps, preserving aliases and list order.
        Remember(0, unused_sets, list);
        CheckCallbacks(true);
    }
    void Save(Object* owner) {
        controller = Hold(owner);
        character=rt.FindClass("Torappu.Battle","Character");
        enemy=rt.FindClass("Torappu.Battle","Enemy");
        projectile=rt.FindClass("Torappu.Battle","Projectile");
        auto* array = rt.FindClass("System","Array","mscorlib");
        auto* integer = rt.FindClass("System","Int32","mscorlib");
        void* it=nullptr;
        while (auto* m = api.class_get_methods(array,&it)) {
            if (std::string_view(api.method_get_name(m))=="Copy" && api.method_get_param_count(m)==3 &&
                rt.ParameterClass(m,0)==array && rt.ParameterClass(m,1)==array &&
                rt.ParameterClass(m,2)==integer) { array_copy=m; break; }
        }
        if (!array_copy) throw std::runtime_error("Missing Array.Copy(Array,Array,int)");
        auto* type = rt.FindClass("Torappu.Battle","BattleController");
        for (auto name : {"s_fixedFrameCnt","s_fixedPlayTime","s_fixedPlayTimeIgnored",
                          "s_fixedPlayTimeFloat","s_deltaPlayTimeFP","s_buildCountInOneFrame",
                          "s_battleUidCounter","s_randomImp","s_randomTrivial"}) {
            auto* field = rt.FindField(type,name);
            if (!(api.field_get_flags(field)&kStatic)) throw std::runtime_error("Clock field not static");
            Remember(0,field,api.class_from_il2cpp_type(api.field_get_type(field)));
        }
        auto* counter = rt.FindField(rt.FindClass("Torappu.Battle", "Buff"), "s_globalCounter");
        if (!(api.field_get_flags(counter) & kStatic))
            throw std::runtime_error("Unexpected buff counter layout");
        Remember(0, counter, api.class_from_il2cpp_type(api.field_get_type(counter)));
        RememberCallbacks(type);
        InspectSceneProjectiles(true);
        Follow(owner);
        for (std::size_t i=0; i<queue.size(); ++i) {
            if (i>=40000 || cells.size()>750000 || bytes.size()>32*1024*1024)
                throw std::runtime_error("Managed frame object budget exceeded");
            RememberObject(queue[i]);
        }
        CheckShotPools();
        index.clear();
        visited.clear();
    }
    void Load(Object* owner) {
        if (tainted || Target(controller)!=owner) throw std::runtime_error("Invalid managed frame owner");
        for (const auto& pose : poses) {
            auto* unit=Target(pose.unit);
            if (rt.GetField<std::uint32_t>(unit,"<instanceUid>k__BackingField")!=pose.uid ||
                !Getter<bool>(unit,pose.enemy ? "get_isAlive":"get_alive"))
                throw std::runtime_error("Active unit left the saved generation");
        }
        tainted=true;
        writes=0;
        InspectSceneProjectiles(false);
        RestoreShotPools();
        std::vector<std::byte> scratch(largest);
        for (const auto& a : arrays) {
            auto length=static_cast<std::int32_t>(a.count);
            std::array<void*,3> args{Target(a.source),Target(a.target),&length};
            rt.Call(nullptr,array_copy,args);
        }
        for (const auto& c : cells) {
            auto* object=Target(c.owner);
            void* data=nullptr;
            if (c.size) {
                data=c.boxed ? rt.Unbox(Target(c.reference)) : bytes.data()+c.offset;
                Read(object,c.field,scratch.data());
                if (!std::memcmp(data,scratch.data(),c.size)) continue;
            } else {
                Object* current=nullptr;
                Read(object,c.field,&current);
                data=Target(c.reference);
                if (current==data) continue;
            }
            if (object) api.field_set_value(object,c.field,data);
            else api.field_static_set_value(c.field,data);
            ++writes;
        }
        // Unity transform and physics state live outside the managed field graph.
        for (auto& pose : poses) {
            auto* unit=Target(pose.unit);
            auto* transform=rt.Call(unit,"get_transform");
            auto pos=Getter<native::Vector3>(transform,"get_position");
            if (std::memcmp(&pos,&pose.position,sizeof(pos))!=0) {
                std::array<void*,1> args{&pose.position};
                rt.Call(transform,"set_position",args);
            }
            if (pose.enemy) {
                auto vel=Getter<native::Vector2>(unit,"get_velocity");
                if (std::memcmp(&vel,&pose.velocity,sizeof(vel))!=0) {
                    std::array<void*,1> args{&pose.velocity};
                    rt.Call(unit,"set_velocity",args);
                }
            }
        }
        for (auto& flight : flights) {
            auto* t=Target(flight.transform);
            auto pos=Getter<native::Vector3>(t,"get_position");
            auto rot=Getter<Rotation>(t,"get_rotation");
            if (std::memcmp(&pos,&flight.position,sizeof(pos))!=0) {
                std::array<void*,1> args{&flight.position};
                rt.Call(t,"set_position",args);
            }
            if (std::memcmp(&rot,&flight.rotation,sizeof(rot))!=0) {
                std::array<void*,1> args{&flight.rotation};
                rt.Call(t,"set_rotation",args);
            }
        }
        CheckShotPools();
        CheckCallbacks(false);
        tainted=false;
    }
    std::string Stats() const {
        return ",\"objects\":"+std::to_string(queue.size())+",\"roots\":"+std::to_string(roots.size())+
               ",\"fields\":"+std::to_string(cells.size())+",\"array_elements\":"+std::to_string(elements)+
               ",\"boxed\":"+std::to_string(mixed)+",\"skipped\":"+std::to_string(skipped)+
               ",\"flight_transforms\":"+std::to_string(flights.size())+
               ",\"projectiles\":"+std::to_string(shots.size())+
               ",\"projectile_pools\":"+std::to_string(shot_pools.size())+
               ",\"projectile_inventory\":"+std::to_string(pool_inventory.size())+
               ",\"returned_projectiles\":"+std::to_string(returned)+
               ",\"reactivated_projectiles\":"+std::to_string(reactivated)+
               ",\"spare_callback_sets\":"+std::to_string(spare_sets.size())+
               ",\"writes\":"+std::to_string(writes);
    }
};

ManagedFrame::ManagedFrame() = default;
ManagedFrame::~ManagedFrame() = default;
void ManagedFrame::Release(Runtime& rt) {
    if (!state_) return;
    if (&rt!=&state_->rt) throw std::runtime_error("Domain mismatch");
    state_->Clear();
    state_.reset();
}
std::string ManagedFrame::Capture(Runtime& rt,Object* controller) {
    if (state_) throw std::runtime_error("Managed frame already held");
    state_=std::make_unique<State>(rt);
    try {
        state_->Save(controller);
        return state_->Stats();
    } catch (...) { Release(rt); throw; }
}
std::string ManagedFrame::Restore(Runtime& rt,Object* controller) {
    if (!state_ || &rt!=&state_->rt) throw std::runtime_error("No managed frame in session");
    state_->Load(controller);
    return state_->Stats();
}

} // namespace ark::il2cpp
