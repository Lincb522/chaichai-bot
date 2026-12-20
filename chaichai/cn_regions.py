"""全量中国行政区划（34 省级 + 353 地级 + 2,867 县/区/县级市 + 主流海外城市）离线地理索引与同名消歧模块。

单一数据源：`assets/cn_regions.json`（~130KB，纯标准库懒加载，毫秒级 0 外网解析）。
供 `weather.py`（坐标解析）与 `gate.py`（自然口语查天气提取）共享。
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re

_ASSET_PATH = Path(__file__).resolve().parent / "assets" / "cn_regions.json"

_MUNICIPALITIES = frozenset({"北京市", "天津市", "上海市", "重庆市"})
_SARS = frozenset({"香港特别行政区", "澳门特别行政区"})

# 一线/直辖市与新一线/省会/强二线城市（同名区县消歧权重用）
_TIER1_CITIES = frozenset({"北京市", "上海市", "广州市", "深圳市"})
_MAJOR_CITIES = frozenset({
    "天津市", "重庆市", "杭州市", "南京市", "成都市", "武汉市", "西安市", "苏州市",
    "长沙市", "郑州市", "青岛市", "大连市", "宁波市", "厦门市", "福州市", "泉州市",
    "无锡市", "佛山市", "东莞市", "合肥市", "济南市", "沈阳市", "哈尔滨市", "长春市",
    "昆明市", "贵阳市", "南宁市", "海口市", "三亚市", "太原市", "石家庄市", "南昌市",
    "兰州市", "银川市", "西宁市", "乌鲁木齐市", "拉萨市", "呼和浩特市", "温州市",
    "珠海市", "中山市", "惠州市", "常州市", "徐州市", "烟台市", "威海市", "金华市",
    "绍兴市", "嘉兴市", "台州市", "香港特别行政区", "澳门特别行政区", "台北市", "高雄市", "台中市",
})

# 自治州/自治县/自治旗民族后缀剥离正则
_ETHNIC_SUFFIX_RE = re.compile(
    r"(?:各族|汉族|壮族|满族|回族|苗族|维吾尔族?|土家族|彝族|蒙古族?|藏族|布依族|侗族|瑶族|朝鲜族|"
    r"白族|哈尼族|哈萨克族?|黎族|傣族|畲族|傈僳族|仡佬族|东乡族|高山族|拉祜族|水族|佤族|纳西族|羌族|"
    r"土族|仫佬族|锡伯族|柯尔克孜族?|达斡尔族|景颇族|毛南族|撒拉族|布朗族|塔吉克族?|阿昌族|普米族|"
    r"鄂温克族|怒族|京族|基诺族|德昂族|保安族|俄罗斯族|裕固族|乌孜别克族?|门巴族|鄂伦春族|独龙族|"
    r"塔塔尔族|赫哲族|珞巴族)+$"
)

# 过于泛指的无母市裸区名（在自由整句扫描中必须有母市修饰才放行）
_GENERIC_FULL_NAMES = frozenset({
    "城区", "郊区", "矿区", "东区", "西区", "南区", "北区", "市中区", "新市区",
})

# 容易与日常汉语词撞车的 2 字裸简称（仅限制在自由整句无边界子串扫描；显式槽位/带后缀/带母市均放行）
_AMBIGUOUS_BARE_ALIASES = frozenset({
    "东区", "西区", "南区", "北区", "中区", "城区", "郊区", "矿区", "新区", "市中",
    "城中", "城东", "城西", "城南", "城北", "新市", "老城", "新城", "北市", "南市",
    "平安", "和平", "光明", "前进", "友好", "复兴", "向阳", "新华", "合作",
    "振兴", "新兴", "解放", "平原", "港口", "红旗", "白云", "青山", "东方",
    "江南", "江北", "河东", "河西", "铁东", "铁西", "双桥", "绿园", "长寿",
    "凤凰", "麒麟", "龙门", "金山", "黑山", "大兴", "永安",
})

# 常用别名直达映射（习惯简称 → 精确标准查询）
_MANUAL_ALIASES: dict[str, str] = {
    "巴州": "巴音郭楞蒙古自治州",
    "博州": "博尔塔拉蒙古自治州",
    "克州": "克孜勒苏柯尔克孜自治州",
    "达茂旗": "达尔罕茂明安联合旗",
    "阿旗": "阿鲁科尔沁旗",
    "东乌旗": "东乌珠穆沁旗",
    "西乌旗": "西乌珠穆沁旗",
    "横琴": "横琴粤澳深度合作区",
    "苏州园区": "苏州工业园区",
    "港岛": "香港特别行政区",
    "香港岛": "香港特别行政区",
    "澳门半岛": "澳门特别行政区",
    "平潭综合实验区": "平潭县",
    "雄安": "雄安新区",
}

# 热门海外城市内置表 (lng, lat, display_name)
OVERSEAS_CITIES: dict[str, tuple[float, float, str]] = {
    "东京": (139.6917, 35.6895, "东京"),
    "tokyo": (139.6917, 35.6895, "东京"),
    "大阪": (135.5023, 34.6937, "大阪"),
    "osaka": (135.5023, 34.6937, "大阪"),
    "京都": (135.7681, 35.0116, "京都"),
    "kyoto": (135.7681, 35.0116, "京都"),
    "名古屋": (136.9066, 35.1815, "名古屋"),
    "横滨": (139.6380, 35.4437, "横滨"),
    "福冈": (130.4017, 33.5902, "福冈"),
    "札幌": (141.3545, 43.0618, "札幌"),
    "冲绳": (127.6809, 26.2124, "冲绳"),
    "首尔": (126.9780, 37.5665, "首尔"),
    "seoul": (126.9780, 37.5665, "首尔"),
    "釜山": (129.0756, 35.1796, "釜山"),
    "济州": (126.5312, 33.4996, "济州"),
    "济州岛": (126.5312, 33.4996, "济州"),
    "新加坡": (103.8198, 1.3521, "新加坡"),
    "singapore": (103.8198, 1.3521, "新加坡"),
    "曼谷": (100.5018, 13.7563, "曼谷"),
    "bangkok": (100.5018, 13.7563, "曼谷"),
    "清迈": (98.9853, 18.7883, "清迈"),
    "普吉": (98.3923, 7.8804, "普吉岛"),
    "普吉岛": (98.3923, 7.8804, "普吉岛"),
    "吉隆坡": (101.6869, 3.1390, "吉隆坡"),
    "胡志明": (106.6297, 10.8231, "胡志明市"),
    "河内": (105.8342, 21.0278, "河内"),
    "巴厘岛": (115.1889, -8.4095, "巴厘岛"),
    "马尼拉": (120.9842, 14.5995, "马尼拉"),
    "伦敦": (-0.1276, 51.5072, "伦敦"),
    "london": (-0.1276, 51.5072, "伦敦"),
    "巴黎": (2.3522, 48.8566, "巴黎"),
    "paris": (2.3522, 48.8566, "巴黎"),
    "柏林": (13.4050, 52.5200, "柏林"),
    "法兰克福": (8.6821, 50.1109, "法兰克福"),
    "慕尼黑": (11.5820, 48.1351, "慕尼黑"),
    "罗马": (12.4964, 41.9028, "罗马"),
    "米兰": (9.1900, 45.4642, "米兰"),
    "马德里": (-3.7038, 40.4168, "马德里"),
    "巴塞罗那": (2.1734, 41.3851, "巴塞罗那"),
    "阿姆斯特丹": (4.9041, 52.3676, "阿姆斯特丹"),
    "苏黎世": (8.5417, 47.3769, "苏黎世"),
    "莫斯科": (37.6173, 55.7558, "莫斯科"),
    "迪拜": (55.2708, 25.2048, "迪拜"),
    "纽约": (-74.0060, 40.7128, "纽约"),
    "new york": (-74.0060, 40.7128, "纽约"),
    "洛杉矶": (-118.2437, 34.0522, "洛杉矶"),
    "旧金山": (-122.4194, 37.7749, "旧金山"),
    "西雅图": (-122.3321, 47.6062, "西雅图"),
    "芝加哥": (-87.6298, 41.8781, "芝加哥"),
    "波士顿": (-71.0589, 42.3601, "波士顿"),
    "华盛顿": (-77.0369, 38.9072, "华盛顿"),
    "硅谷": (-122.0322, 37.3230, "硅谷"),
    "多伦多": (-79.3832, 43.6532, "多伦多"),
    "温哥华": (-123.1207, 49.2827, "温哥华"),
    "蒙特利尔": (-73.5673, 45.5017, "蒙特利尔"),
    "悉尼": (151.2093, -33.8688, "悉尼"),
    "sydney": (151.2093, -33.8688, "悉尼"),
    "墨尔本": (144.9631, -37.8136, "墨尔本"),
    "奥克兰": (174.7633, -36.8485, "奥克兰"),
}


@dataclass(frozen=True)
class RegionRecord:
    name: str
    level: int  # 1=省/直辖市/特区, 2=地级市/自治州/地区/盟, 3=市辖区/县级市/县/自治县/旗/新区
    city: str
    prov: str
    lng: float
    lat: float
    short: str
    aliases: tuple[str, ...]
    priority: int
    display: str


def _short_prov_name(prov: str) -> str:
    for suf in ("特别行政区", "维吾尔自治区", "回族自治区", "壮族自治区", "自治区", "省", "市"):
        if prov.endswith(suf) and len(prov) - len(suf) >= 2:
            return prov[:-len(suf)]
    return prov


def _short_city_name(city: str) -> str:
    if not city:
        return ""
    for suf in ("特别行政区", "自治州", "地区", "市", "盟"):
        if city.endswith(suf):
            base = city[:-len(suf)]
            if suf == "自治州":
                base = _ETHNIC_SUFFIX_RE.sub("", base)
            if len(base) >= 2:
                return base
    return city


def _extract_region_aliases(name: str, level: int) -> tuple[str, tuple[str, ...]]:
    """返回 (主简称, 全部非全称别名元组)。2 字县名如赵县/曹县绝不生成单字简称。"""
    aliases: list[str] = []
    if level == 1:
        short = _short_prov_name(name)
        if short != name and len(short) >= 2:
            aliases.append(short)
        return short, tuple(aliases)

    for suf in ("粤澳深度合作区", "自治州", "自治县", "自治旗", "联合旗", "地区", "林区", "特区", "新区"):
        if name.endswith(suf):
            base = name[:-len(suf)]
            if suf in ("自治州", "自治县", "自治旗", "联合旗"):
                stripped = _ETHNIC_SUFFIX_RE.sub("", base)
                if len(stripped) >= 2:
                    if suf == "自治州":
                        aliases.append(stripped + "州")
                    elif suf == "自治县":
                        aliases.append(stripped + "县")
                    elif suf in ("自治旗", "联合旗"):
                        aliases.append(stripped + "旗")
                    aliases.append(stripped)
                    return stripped, tuple(dict.fromkeys(aliases))
            if len(base) >= 2:
                aliases.append(base)
                return base, tuple(dict.fromkeys(aliases))
            return name, ()

    for suf in ("市", "区", "县", "盟", "旗"):
        if name.endswith(suf) and len(name) - len(suf) >= 2:
            base = name[:-len(suf)]
            aliases.append(base)
            return base, tuple(aliases)

    return name, ()


def _compute_priority(name: str, level: int, city: str, prov: str) -> int:
    if level == 1:
        if name in _MUNICIPALITIES or name in _SARS:
            return 600
        return 420
    if level == 2:
        score = 450 if name.endswith("市") else 380
        if name in _TIER1_CITIES:
            score += 90
        elif name in _MAJOR_CITIES:
            score += 60
        return score
    # level == 3 (区/县/县级市/新区)
    score = 100
    if city in _TIER1_CITIES:
        score += 90
    elif city in _MUNICIPALITIES or city in _SARS:
        score += 75
    elif city in _MAJOR_CITIES:
        score += 60
    elif not city:
        # 省直管县级市 / 国家级新区（如仙桃市、济源市、石河子市、雄安新区）
        score += 40
    if name.endswith("市"):
        score += 30
    elif name.endswith("新区"):
        score += 25
    elif name.endswith("区"):
        score += 15
    return score


def _format_display_name(name: str, level: int, city: str, prov: str, short: str, has_short_collision: bool) -> str:
    if level == 1:
        # 吉林省与地级吉林市同名，保留「吉林省」确保 100% 往返无损
        if name == "吉林省":
            return name
        return short
    if level == 2:
        prov_short = _short_prov_name(prov)
        base = name
        if len(base) > 8 and base.endswith("自治州") and len(short) >= 2:
            base = short + "州"
        if has_short_collision:
            if base.startswith(prov_short):
                return base
            if base.endswith("市") or short in {"海南", "海东", "海西"}:
                return f"{base}（{prov_short}）"
            return base
        return short if name.endswith("市") else base
    # level == 3：区/县/县级市统一带所属市（或所属省）消歧，超长自治县/旗用简写防移动端折行与 callback 超长
    disp_name = name
    if len(disp_name) > 8:
        if disp_name.endswith("自治县") and len(short) >= 2:
            disp_name = short + "县"
        elif disp_name.endswith(("自治旗", "联合旗")) and len(short) >= 2:
            disp_name = short + "旗"
        elif disp_name.endswith("粤澳深度合作区") and len(short) >= 2:
            disp_name = short
    parent = _short_city_name(city) if city else _short_prov_name(prov)
    if parent and parent != disp_name and not disp_name.startswith(parent):
        return f"{disp_name}（{parent}）"
    return disp_name


class _RegionIndex:
    def __init__(self) -> None:
        raw = json.loads(_ASSET_PATH.read_text(encoding="utf-8"))
        rows = raw.get("items") or []

        # 先统计简称碰撞，便于地级市重名时自动在显示名带省名（如 朝阳市（辽宁））
        short_counts: dict[str, int] = {}
        pre: list[tuple[str, int, str, str, float, float, str, tuple[str, ...]]] = []
        for row in rows:
            name, level, city, prov, lng, lat = str(row[0]), int(row[1]), str(row[2]), str(row[3]), float(row[4]), float(row[5])
            short, aliases = _extract_region_aliases(name, level)
            short_counts[short] = short_counts.get(short, 0) + 1
            pre.append((name, level, city, prov, lng, lat, short, aliases))

        self.records: list[RegionRecord] = []
        self.by_full: dict[str, list[RegionRecord]] = {}
        self.by_alias: dict[str, list[RegionRecord]] = {}
        self.by_parent_key: dict[str, list[RegionRecord]] = {}  # 省/市名（全称或简称）→ 其下属所有子项
        self.parent_tokens: set[str] = set()  # 所有合法省/市名与简称（供组合切分）
        self.text_scan_tokens: list[tuple[str, bool]] = []  # (token, is_full_name) 按长度降序

        # 供扫描加速的 token 集合（长度分组）
        scan_full_set: set[str] = set()
        scan_alias_set: set[str] = set()

        for name, level, city, prov, lng, lat, short, aliases in pre:
            prio = _compute_priority(name, level, city, prov)
            disp = _format_display_name(
                name, level, city, prov, short,
                has_short_collision=(level == 2 and short_counts.get(short, 0) > 1),
            )
            rec = RegionRecord(
                name=name,
                level=level,
                city=city,
                prov=prov,
                lng=lng,
                lat=lat,
                short=short,
                aliases=aliases,
                priority=prio,
                display=disp,
            )
            self.records.append(rec)
            self.by_full.setdefault(name, []).append(rec)
            for al in aliases:
                self.by_alias.setdefault(al, []).append(rec)

            # 注册父级映射（省/市 → 下属市/区县）
            if level >= 2:
                prov_short = _short_prov_name(prov)
                for pk in {prov, prov_short}:
                    if pk:
                        self.by_parent_key.setdefault(pk, []).append(rec)
                        self.parent_tokens.add(pk)
            if level == 3 and city:
                city_short = _short_city_name(city)
                for ck in {city, city_short}:
                    if ck:
                        self.by_parent_key.setdefault(ck, []).append(rec)
                        self.parent_tokens.add(ck)

            # 加入整句扫描词典
            if len(name) >= 2:
                scan_full_set.add(name)
            for al in aliases:
                if len(al) >= 2:
                    scan_alias_set.add(al)

        # 每个桶内按优先级降序预排序
        for bucket in self.by_full.values():
            bucket.sort(key=lambda r: r.priority, reverse=True)
        for bucket in self.by_alias.values():
            bucket.sort(key=lambda r: r.priority, reverse=True)

        # 父级前缀按长度降序，用于高效切分「省/市 + 区/县」
        self.parent_tokens_by_len: dict[int, set[str]] = {}
        for tok in self.parent_tokens:
            self.parent_tokens_by_len.setdefault(len(tok), set()).add(tok)
        self.parent_lens_desc: tuple[int, ...] = tuple(sorted(self.parent_tokens_by_len.keys(), reverse=True))

        # 用于整句 O(N * max_len) 扫描的哈希表（按字长分桶，彻底避免遍历 3000+ 条正则！）
        self.scan_full_by_len: dict[int, set[str]] = {}
        for tok in scan_full_set:
            self.scan_full_by_len.setdefault(len(tok), set()).add(tok)
        self.scan_full_lens_desc: tuple[int, ...] = tuple(sorted(self.scan_full_by_len.keys(), reverse=True))

        self.scan_alias_by_len: dict[int, set[str]] = {}
        for tok in scan_alias_set:
            if tok not in scan_full_set:
                self.scan_alias_by_len.setdefault(len(tok), set()).add(tok)
        for tok in _MANUAL_ALIASES:
            if len(tok) >= 2 and tok not in scan_full_set:
                self.scan_alias_by_len.setdefault(len(tok), set()).add(tok)
        for tok in OVERSEAS_CITIES:
            if len(tok) >= 2 and all("\u4e00" <= ch <= "\u9fff" for ch in tok) and tok not in scan_full_set:
                self.scan_alias_by_len.setdefault(len(tok), set()).add(tok)
        self.scan_alias_lens_desc: tuple[int, ...] = tuple(sorted(self.scan_alias_by_len.keys(), reverse=True))

    def _match_in_records(self, sub: str, candidates: list[RegionRecord]) -> RegionRecord | None:
        if not sub or not candidates:
            return None
        exact = [r for r in candidates if r.name == sub]
        if exact:
            exact.sort(key=lambda r: r.priority, reverse=True)
            return exact[0]
        aliased = [r for r in candidates if sub in r.aliases or r.short == sub]
        if aliased:
            aliased.sort(key=lambda r: r.priority, reverse=True)
            return aliased[0]
        # 允许容错去单字行政后缀再试（如把某县级市误打成「晋江区」时退回按「晋江」匹配）
        if len(sub) >= 3 and sub[-1] in "市区县镇":
            base = sub[:-1]
            relaxed = [r for r in candidates if r.short == base or base in r.aliases]
            if relaxed:
                relaxed.sort(key=lambda r: r.priority, reverse=True)
                return relaxed[0]
        return None

    def resolve(self, query: str) -> tuple[float, float, str] | None:
        raw = str(query or "").strip()
        if not raw:
            return None
        low = raw.lower()
        if low in OVERSEAS_CITIES:
            return OVERSEAS_CITIES[low]

        # 兼容展示格式往返解析：「丰泽区（泉州）」「朝阳区(长春)」「朝阳市（辽宁）」→ 重组为「父级 + 名称」
        m_paren = re.fullmatch(r"([^()（）]{2,20})[（(]([^()（）]{2,12})[）)]", raw)
        if m_paren:
            child_part, parent_part = m_paren.group(1).strip(), m_paren.group(2).strip()
            children = self.by_parent_key.get(parent_part) or []
            if children:
                hit = self._match_in_records(child_part, children)
                if hit is not None:
                    return hit.lng, hit.lat, hit.display
            raw = f"{parent_part}{child_part}"

        # 去掉分隔空白、斜杠、横杠、逗号，保留纯地名串联串
        compact = re.sub(r"[\s/\\,，·\-_]+", "", raw)
        if not compact:
            return None

        # 习惯别名直达
        mapped = _MANUAL_ALIASES.get(compact)
        if mapped:
            compact = mapped

        # 1. 精确全称匹配（如 朝阳市、朝阳区、丰泽区、晋江市、泉州市、大理白族自治州）
        exact_hits = self.by_full.get(compact)
        if exact_hits:
            r = exact_hits[0]
            return r.lng, r.lat, r.display

        # 2. 简称匹配（如 泉州、丰泽、晋江、义乌、大理、浦东、雄安）
        alias_hits = self.by_alias.get(compact)
        if alias_hits:
            r = alias_hits[0]
            return r.lng, r.lat, r.display

        # 3. 组合消歧匹配：「省 + 市」「市 + 区/县」「省 + 区/县」「省 + 市 + 区/县」
        # 例：泉州丰泽 / 泉州市丰泽区 / 福建省泉州市丰泽区 / 北京朝阳 / 长春朝阳 / 杭州西湖 / 南昌西湖 / 宁波江北
        if len(compact) >= 4:
            for plen in self.parent_lens_desc:
                if plen >= len(compact) - 1:
                    continue
                head = compact[:plen]
                if head not in self.parent_tokens_by_len[plen]:
                    continue
                tail = compact[plen:].lstrip("的")
                if len(tail) < 2:
                    continue
                children = self.by_parent_key.get(head) or []
                hit = self._match_in_records(tail, children)
                if hit is not None:
                    return hit.lng, hit.lat, hit.display
                # 支持三级连写：福建省 + 泉州市 + 丰泽区
                for plen2 in self.parent_lens_desc:
                    if plen2 >= len(tail) - 1:
                        continue
                    head2 = tail[:plen2]
                    if head2 not in self.parent_tokens_by_len[plen2]:
                        continue
                    tail2 = tail[plen2:].lstrip("的")
                    if len(tail2) < 2:
                        continue
                    sub_children = [r for r in (self.by_parent_key.get(head2) or []) if r in children]
                    hit2 = self._match_in_records(tail2, sub_children)
                    if hit2 is not None:
                        return hit2.lng, hit2.lat, hit2.display

        # 4. 容错：用户可能把区/县/市后缀打偏（如「晋江区」「平潭市」「顺德市」「义乌区」），剥离 1 字后缀后再查
        if len(compact) >= 3 and compact[-1] in "市区县省":
            base = compact[:-1]
            hits = self.by_full.get(base) or self.by_alias.get(base)
            if hits:
                r = hits[0]
                return r.lng, r.lat, r.display

        return None

    def _find_parent_prefix_at(self, text: str, start: int, candidate_records: list[RegionRecord]) -> str | None:
        """检查 text[start:] 左侧紧邻是否写明了其所属省或市（允许中间隔 0-1 个空格或「的」）。"""
        if start < 2 or not candidate_records:
            return None
        end = start
        while end > 0 and text[end - 1] in " \t的·-/":
            end -= 1
        if end < 2:
            return None
        valid_parents: set[str] = set()
        for r in candidate_records:
            if r.city:
                valid_parents.add(r.city)
                valid_parents.add(_short_city_name(r.city))
            if r.prov:
                valid_parents.add(r.prov)
                valid_parents.add(_short_prov_name(r.prov))
        # 优先匹配更长的父级（如「北京市」优于「北京」，「泉州市」优于「泉州」）
        for plen in self.parent_lens_desc:
            if plen > end:
                continue
            seg = text[end - plen : end]
            if seg in valid_parents:
                return seg
        return None

    def find_in_text(self, text: str) -> str | None:
        """从自然语言句子中高效抽取全国任意省/地级市/县级市/区/县（或「省/市+区/县」组合）。

        O(L * max_token_len) 哈希窗口扫描，单次 < 0.05ms。
        """
        s = str(text or "").strip()
        if len(s) < 2:
            return None
        n = len(s)

        # 第一遍：匹配带行政后缀的完整全称，择优选择最具体/跨度最大的命中
        # 例：「泉州市丰泽区」优先返回「泉州市丰泽区」而非「泉州市」；「济南市中区」优先返回「济南市中区」而非「济南市」
        full_candidates: list[tuple[int, int, int, str]] = []  # (specificity, has_parent, total_len, text)
        for length in self.scan_full_lens_desc:
            if length > n:
                continue
            bucket = self.scan_full_by_len[length]
            for i in range(0, n - length + 1):
                tok = s[i : i + length]
                if tok not in bucket:
                    continue
                recs = self.by_full.get(tok) or []
                parent = self._find_parent_prefix_at(s, i, recs)
                if parent:
                    lvl = max((r.level for r in recs), default=1)
                    comb = f"{parent}{tok}"
                    full_candidates.append((lvl, 1, len(comb), comb))
                    continue
                if tok in _GENERIC_FULL_NAMES:
                    # 裸「城区/东区/市中区」等无母市修饰时跳过，防误伤日常语句
                    continue
                lvl = max((r.level for r in recs), default=1)
                full_candidates.append((lvl, 0, len(tok), tok))
        if full_candidates:
            full_candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
            return full_candidates[0][3]

        # 第二遍：捕获「母市/省 + 简称」（含原本在黑名单里的区，如「深圳光明」「天津和平」「广州白云」「北京大兴」「重庆江北」「泉州丰泽」「北京朝阳」）
        combo_candidates: list[tuple[int, int, str]] = []  # (specificity, total_len, text)
        for length in self.scan_alias_lens_desc:
            if length > n:
                continue
            bucket = self.scan_alias_by_len[length]
            for i in range(0, n - length + 1):
                tok = s[i : i + length]
                if tok not in bucket:
                    continue
                recs = self.by_alias.get(tok) or []
                if recs:
                    parent = self._find_parent_prefix_at(s, i, recs)
                    if parent:
                        lvl = max((r.level for r in recs), default=1)
                        comb = f"{parent}{tok}"
                        combo_candidates.append((lvl, len(comb), comb))
        if combo_candidates:
            combo_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
            return combo_candidates[0][2]

        # 第三遍：全国地级市/县级市/区/县/海外城市无歧义简称（按长度降序，自动跳过日常高频撞车词）
        for length in self.scan_alias_lens_desc:
            if length > n:
                continue
            bucket = self.scan_alias_by_len[length]
            for i in range(0, n - length + 1):
                tok = s[i : i + length]
                if tok not in bucket:
                    continue
                if tok in _AMBIGUOUS_BARE_ALIASES:
                    continue
                return tok

        # 第四遍：英文海外城市词边界匹配（保留原词切片，如 Tokyo / London / New York，交给 resolve_cn_region 统一解析）
        for key in sorted((k for k in OVERSEAS_CITIES if k.isascii()), key=len, reverse=True):
            m = re.search(rf"(?<![a-zA-Z]){re.escape(key)}(?![a-zA-Z])", s, flags=re.I)
            if m:
                return s[m.start() : m.end()]

        return None


@lru_cache(maxsize=1)
def get_region_index() -> _RegionIndex:
    return _RegionIndex()


def resolve_cn_region(query: str) -> tuple[float, float, str] | None:
    """离线 0 外网解析全国 3,250+ 省/地级市/县级市/区/县及热门海外城市坐标。"""
    return get_region_index().resolve(query)


def find_cn_region_in_text(text: str) -> str | None:
    """从自然语言天气问句中精准定位全国任意城市/区县名（支持省/市+区/县组合消歧）。"""
    return get_region_index().find_in_text(text)


def region_stats() -> dict[str, int]:
    idx = get_region_index()
    counts = {1: 0, 2: 0, 3: 0}
    for r in idx.records:
        counts[r.level] = counts.get(r.level, 0) + 1
    return {
        "total": len(idx.records),
        "provinces": counts[1],
        "prefectures": counts[2],
        "counties": counts[3],
        "overseas": len({v[2] for v in OVERSEAS_CITIES.values()}),
    }
