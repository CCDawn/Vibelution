// Keep a single exit value fixed. Only delete predecessors with no other
// consumer or goal obligation. Unlike pair ranking, either new value may
// occur in just one relation between old values.
struct Cones {
    using Mask = std::bitset<368>;
    struct Form { Value value; int x, y, op, previous; };
    struct Want { Value value; Edge output; };
    Search &s;
    const std::vector<Edge> &seed;
    const int n;
    Value *stats;
    std::vector<Form> forms;
    std::unordered_map<Value,int> head;
    Mask removed, blocked;

    Cones(Search &search, const std::vector<Edge> &path, Value *counts)
        : s(search), seed(path), n(int(s.nodes.size())), stats(counts) {}

    void build() {
        head.reserve(n*n);
        forms.reserve(n*n);
        auto put = [&](Value z, int x, int y, int op) {
            if (!z || z > s.cap || s.ids.count(z)) return;
            int &first = head.try_emplace(z,-1).first->second;
            forms.push_back({z,x,y,op,first});
            first = int(forms.size())-1;
        };
        for (int i=0; i<n; ++i) for (int j=0; j<=i; ++j) {
            int x=i, y=j;
            if (s.nodes[x].value<s.nodes[y].value) std::swap(x,y);
            Value a=s.nodes[x].value, b=s.nodes[y].value;
            put(a+b,x,y,'+');
            put(a-b,x,y,'-');
            if (a<=s.cap/b) put(a*b,x,y,'*');
            if (a%b==0) put(a/b,x,y,'/');
        }
    }

    // Invert an operation with output t and known operand b. The inverse
    // may need to swap subtraction or division operands.
    template<class F>
    bool inverse(Value t, Value b, int result, int known, int hole, F visit) {
        return (t>b && visit(t-b,Edge{hole,known,result,'+'})) ||
               (t+b<=s.cap && visit(t+b,Edge{hole,known,result,'-'})) ||
               (b>t && visit(b-t,Edge{known,hole,result,'-'})) ||
               (t%b==0 && visit(t/b,Edge{hole,known,result,'*'})) ||
               (t<=s.cap/b && visit(t*b,Edge{hole,known,result,'/'})) ||
               (b%t==0 && visit(b/t,Edge{known,hole,result,'/'}));
    }

    int lookup(Value value) {
        auto it=head.find(value);
        if (it==head.end()) return -1;
        ++stats[4];
        for (int i=it->second; i>=0; i=forms[i].previous)
            if (!blocked[forms[i].x] && !blocked[forms[i].y]) return i;
        ++stats[5];
        return -1;
    }

    // Regions outside the cut keep their original equations. Dependents
    // of the exit may only be emitted after the replacement.
    bool finish(Form a, const Form *b, Edge output) {
        s.add(a.value,false,false);
        if (b) s.add(b->value,false,false);
        for (auto e:seed) if (!blocked[e.result]) s.best.push_back(e);
        s.best.push_back({a.x,a.y,n,a.op});
        if (b) s.best.push_back({b->x,b->y,n+1,b->op});
        s.best.push_back(output);
        for (auto e:seed)
            if (blocked[e.result] && !removed[e.result]) s.best.push_back(e);
        if (!b) ++stats[6];
        ++stats[7];
        return true;
    }

    bool replace(int root, int size, const std::vector<int> &order, int quota) {
        const Value target=s.nodes[root].value;
        std::vector<Want> holes;
        for (int i:order) if (!blocked[i]) {
            if (inverse(target,s.nodes[i].value,root,i,n+1,[&](Value h, Edge e) {
                if (s.ids.count(h)) return false;
                ++stats[1];
                int a=lookup(h);
                if (a>=0) {
                    if (e.x==n+1) e.x=n;
                    if (e.y==n+1) e.y=n;
                    return finish(forms[a],nullptr,e);
                }
                if (size>=4) holes.push_back({h,e});
                return false;
            })) return true;
        }
        if (size<4) return false;
        // Serial: t = f(g(h, old), old). Balanced: t = f(h, k).
        // Only h and k need indexing. The connecting value in a serial
        // expression does not have to be derivable from two old operands.
        int serial=quota*(s.share ? 1 : 2);
        for (auto hole:holes) {
            if (serial<=0) break;
            for (int i:order) {
                if (blocked[i]) continue;
                if (--serial<0) break;
                ++stats[3];
                if (inverse(hole.value,s.nodes[i].value,n+1,i,n,[&](Value h, Edge e) {
                    if (h==hole.value) return false;
                    int a=lookup(h);
                    if (a<0) return false;
                    Form b{hole.value,e.x,e.y,e.op,-1};
                    return finish(forms[a],&b,hole.output);
                })) return true;
            }
        }
        int balanced=quota*(s.share ? 2 : 1);
        int m=int(forms.size());
        if (!m) return false;
        int start=s.rng()%m;
        for (int j=0; j<m && balanced>0; ++j) {
            const auto &a=forms[(start+j)%m];
            if (blocked[a.x] || blocked[a.y]) continue;
            --balanced;
            ++stats[2];
            if (inverse(target,a.value,root,n,n+1,[&](Value h, Edge e) {
                if (h==a.value) return false;
                int b=lookup(h);
                return b>=0 && finish(a,&forms[b],e);
            })) return true;
        }
        return false;
    }

    void run(int trials) {
        struct Region { int root; Mask cut; };
        std::vector<Region> regions;
        std::vector<int> users(n),order;
        for (auto e:seed) { ++users[e.x]; ++users[e.y]; }
        for (auto e:seed) {
            auto pending=users;
            Mask cut;
            cut.set(e.result);
            for (auto it=seed.rbegin();it!=seed.rend();++it) {
                if (!cut[it->result]) continue;
                for (int src:{it->x,it->y})
                    if (!--pending[src] && !s.nodes[src].input && !s.nodes[src].goal)
                        cut.set(src);
            }
            if (cut.count()>=3) regions.push_back({e.result,cut});
        }
        if (regions.empty()) return;
        build();
        for (int i=0;i<n;++i) order.push_back(i);
        std::shuffle(order.begin(),order.end(),s.rng);
        std::stable_partition(order.begin(),order.end(),[&](int i) {
            return std::any_of(s.widths.begin(),s.widths.end(),
                [&](int w){ return s.nodes[i].value%w==0; });
        });
        std::stable_sort(regions.begin(),regions.end(),
            [](const Region &a,const Region &b){return a.cut.count()>b.cut.count();});
        int large=std::count_if(regions.begin(),regions.end(),
            [](const Region &r){return r.cut.count()>=4;});
        const int quota=std::max(1,trials*64/std::max(1,large));
        for (const auto &r:regions) {
            ++stats[0];
            removed=r.cut;
            blocked=removed;
            for (auto e:seed)
                if (blocked[e.x] || blocked[e.y]) blocked.set(e.result);
            if (replace(r.root,int(removed.count()),order,quota)) break;
        }
    }
};
