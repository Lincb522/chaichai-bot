"""柴柴双引擎全维实时气象模块（纯标准库）：
1. 主引擎：彩云天气 API v2.6（实况 + 6 项国标空气污染物 + 分钟级降雨 + 官方气象预警 + 24h 逐小时 + 7 天预报 + 原生生活指数）
2. 零配置主力引擎：Open-Meteo（免 Key 并行拉取实况大气指标 + 24h 逐小时 + 7 天预报 + 6 项空气污染物与沙尘 + UV + 日出日落）
3. 离线全量地理库：内置中国 3,254 个省/地级市/县级市/市辖区/县/新区/港澳台及 47 个热门海外城市坐标 + Open-Meteo 全球兜底。
4. 扩展维度：蒲福风级、气压、能见度、云量、露点、首要污染物、精确月相/日照/黄金时刻/节气提示、7 大生活指数与 4 视图交互卡片。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
import json
import logging
import math
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from .cn_regions import resolve_cn_region

log = logging.getLogger("chaichai.weather")
_BJT = timezone(timedelta(hours=8))

# 兼容兜底坐标表（主要离线解析由 cn_regions.resolve_cn_region 覆盖全国 3,254 个省市区县）
_CITY_COORDS: dict[str, tuple[float, float, str]] = {
    "北京": (116.4074, 39.9042, "北京"), "上海": (121.4737, 31.2304, "上海"),
    "广州": (113.2644, 23.1291, "广州"), "深圳": (114.0579, 22.5431, "深圳"),
    "杭州": (120.1551, 30.2741, "杭州"), "泉州": (118.6757, 24.8741, "泉州"),
    "东京": (139.6917, 35.6895, "东京"), "伦敦": (-0.1276, 51.5072, "伦敦"),
    "纽约": (-74.0060, 40.7128, "纽约"),
}

_CAIYUN_SKYCON: dict[str, tuple[str, str]] = {
    "CLEAR_DAY": ("晴", "☀️"),
    "CLEAR_NIGHT": ("晴夜", "🌙"),
    "PARTLY_CLOUDY_DAY": ("多云", "⛅"),
    "PARTLY_CLOUDY_NIGHT": ("多云", "☁️"),
    "CLOUDY": ("阴", "☁️"),
    "LIGHT_HAZE": ("轻度雾霾", "🌫️"),
    "MODERATE_HAZE": ("中度雾霾", "🌫️"),
    "HEAVY_HAZE": ("重度雾霾", "😷"),
    "LIGHT_RAIN": ("小雨", "🌦️"),
    "MODERATE_RAIN": ("中雨", "🌧️"),
    "HEAVY_RAIN": ("大雨", "🌧️"),
    "STORM_RAIN": ("暴雨", "⛈️"),
    "FOG": ("雾", "🌫️"),
    "LIGHT_SNOW": ("小雪", "🌨️"),
    "MODERATE_SNOW": ("中雪", "❄️"),
    "HEAVY_SNOW": ("大雪", "❄️"),
    "STORM_SNOW": ("暴雪", "❄️"),
    "DUST": ("浮尘", "💨"),
    "SAND": ("沙尘", "💨"),
    "WIND": ("大风", "💨"),
}

_WMO_CODES: dict[int, tuple[str, str]] = {
    0: ("晴", "☀️"), 1: ("大部晴朗", "🌤️"), 2: ("多云", "⛅"), 3: ("阴", "☁️"),
    45: ("雾", "🌫️"), 48: ("冻雾", "🌫️"),
    51: ("毛毛雨", "🌦️"), 53: ("小雨", "🌦️"), 55: ("密毛毛雨", "🌧️"),
    56: ("冻毛毛雨", "🌧️"), 57: ("冻雨", "🌧️"),
    61: ("小雨", "🌦️"), 63: ("中雨", "🌧️"), 65: ("大雨", "🌧️"),
    66: ("冻雨", "🌧️"), 67: ("强冻雨", "🌧️"),
    71: ("小雪", "🌨️"), 73: ("中雪", "❄️"), 75: ("大雪", "❄️"), 77: ("雪粒", "❄️"),
    80: ("阵雨", "🌦️"), 81: ("强阵雨", "🌧️"), 82: ("暴雨", "⛈️"),
    85: ("阵雪", "🌨️"), 86: ("强阵雪", "❄️"),
    95: ("雷阵雨", "⛈️"), 96: ("雷暴伴冰雹", "⛈️"), 99: ("强雷暴冰雹", "⛈️"),
}

_WIND_DIRS = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")

# 蒲福风级标准表 (上限 km/h, 等级, 中文名)
_BEAUFORT_SCALE: tuple[tuple[float, int, str], ...] = (
    (1.0, 0, "无风"),
    (5.5, 1, "软风"),
    (11.9, 2, "轻风"),
    (19.9, 3, "微风"),
    (28.9, 4, "和风"),
    (38.9, 5, "清风"),
    (49.9, 6, "强风"),
    (61.9, 7, "疾风"),
    (74.9, 8, "大风"),
    (88.9, 9, "烈风"),
    (102.9, 10, "狂风"),
    (117.9, 11, "暴风"),
    (9999.0, 12, "飓风"),
)

# 24 节气公历近似日期（误差 <= 1 天，用于节气临近氛围提示）
_SOLAR_TERMS: tuple[tuple[int, int, str, str], ...] = (
    (1, 5, "小寒", "❄️"), (1, 20, "大寒", "❄️"),
    (2, 4, "立春", "🌱"), (2, 19, "雨水", "🌧️"),
    (3, 5, "惊蛰", "⚡"), (3, 20, "春分", "🌸"),
    (4, 4, "清明", "🌿"), (4, 20, "谷雨", "🌾"),
    (5, 5, "立夏", "☀️"), (5, 21, "小满", "🌾"),
    (6, 5, "芒种", "🌾"), (6, 21, "夏至", "☀️"),
    (7, 7, "小暑", "🔥"), (7, 22, "大暑", "🔥"),
    (8, 7, "立秋", "🍂"), (8, 23, "处暑", "🍂"),
    (9, 7, "白露", "💧"), (9, 23, "秋分", "🍁"),
    (10, 8, "寒露", "💧"), (10, 23, "霜降", "🌫️"),
    (11, 7, "立冬", "🧣"), (11, 22, "小雪", "🌨️"),
    (12, 7, "大雪", "❄️"), (12, 21, "冬至", "🥟"),
)


def _wind_dir_zh(deg: float) -> str:
    idx = int(((float(deg) + 22.5) % 360) // 45)
    return _WIND_DIRS[idx] + "风"


def _beaufort_scale(wind_kmh: float) -> tuple[int, str]:
    v = max(0.0, float(wind_kmh or 0.0))
    for limit, lvl, label in _BEAUFORT_SCALE:
        if v <= limit:
            return lvl, label
    return 12, "飓风"


def _wmo_to_cond_icon(code: int, *, is_day: bool = True) -> tuple[str, str]:
    cond, icon = _WMO_CODES.get(code, ("多云", "⛅"))
    if not is_day:
        if code == 0:
            return "晴夜", "🌙"
        if code == 1:
            return "晴间少云", "🌙"
        if code == 2:
            return "多云", "☁️"
    return cond, icon


def _aqi_level(aqi: int) -> str:
    if aqi <= 0:
        return ""
    if aqi <= 50:
        return "优"
    if aqi <= 100:
        return "良"
    if aqi <= 150:
        return "轻度污染"
    if aqi <= 200:
        return "中度污染"
    if aqi <= 300:
        return "重度污染"
    return "严重污染"


def _uv_level(uv: float) -> str:
    v = max(0.0, float(uv or 0.0))
    if v < 0.5:
        return "极弱"
    if v < 3.0:
        return "弱"
    if v < 6.0:
        return "中等"
    if v < 8.0:
        return "较强"
    if v < 11.0:
        return "很强"
    return "极强"


def _calc_primary_pollutant(
    *,
    aqi: int,
    pm25: float,
    pm10: float,
    o3: float,
    no2: float,
    so2: float,
    co_mg: float,
) -> str:
    """基于国标 IAQI 阈值比例推算首要污染物（AQI <= 50 为优，无首要污染物）。"""
    if aqi > 0 and aqi <= 50:
        return "无（空气优）"
    # 各污染物 24h/1h 二级浓度参考基准（用于识别相对最突出项）
    ratios = {
        "PM2.5": pm25 / 75.0 if pm25 > 0 else 0.0,
        "PM10": pm10 / 150.0 if pm10 > 0 else 0.0,
        "O₃臭氧": o3 / 160.0 if o3 > 0 else 0.0,
        "NO₂": no2 / 80.0 if no2 > 0 else 0.0,
        "SO₂": so2 / 150.0 if so2 > 0 else 0.0,
        "CO": co_mg / 4.0 if co_mg > 0 else 0.0,
    }
    best_name, best_val = max(ratios.items(), key=lambda kv: kv[1])
    return best_name if best_val >= 0.25 else "无明显污染"


def _calc_moon_phase(dt: datetime | None = None) -> tuple[str, str, int]:
    """纯天文朔望月算法，返回 (月相名, 图标, 亮面百分比)。"""
    now = dt or datetime.now(_BJT)
    # 基准已知新月：2000-01-06 18:14 UTC
    ref = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)
    synodic = 29.53058867
    days = (now.astimezone(timezone.utc) - ref).total_seconds() / 86400.0
    phase = (days % synodic) / synodic  # 0.0 .. 1.0
    illum = int(round((1.0 - math.cos(2.0 * math.pi * phase)) * 50.0))
    if phase < 0.03 or phase >= 0.97:
        return "新月", "🌑", illum
    if phase < 0.22:
        return "蛾眉月", "🌒", illum
    if phase < 0.28:
        return "上弦月", "🌓", illum
    if phase < 0.47:
        return "盈凸月", "🌔", illum
    if phase < 0.53:
        return "满月", "🌕", illum
    if phase < 0.72:
        return "亏凸月", "🌖", illum
    if phase < 0.78:
        return "下弦月", "🌗", illum
    return "残月", "🌘", illum


def _calc_solar_term_hint(dt: datetime | None = None) -> str:
    """判断当日或未来 3 天内是否临近二十四节气。"""
    now = (dt or datetime.now(_BJT)).date()
    for month, day, name, emoji in _SOLAR_TERMS:
        try:
            td = datetime(now.year, month, day).date()
        except ValueError:
            continue
        diff = (td - now).days
        if diff == 0:
            return f"{emoji} 今日{name}"
        if 1 <= diff <= 3:
            return f"{emoji} {diff}天后{name}"
    return ""


def _parse_hhmm(raw: str) -> str:
    s = str(raw or "").strip()
    if "T" in s:
        s = s.split("T", 1)[1]
    return s[:5] if len(s) >= 5 and ":" in s[:5] else ""


def _calc_daylight_and_golden(sunrise: str, sunset: str) -> tuple[str, str]:
    """根据日出日落 HH:MM 计算白昼时长与日落前摄影黄金时刻。"""
    if not (sunrise and sunset and ":" in sunrise and ":" in sunset):
        return "", ""
    try:
        sh, sm = (int(x) for x in sunrise.split(":", 1))
        eh, em = (int(x) for x in sunset.split(":", 1))
        start_m = sh * 60 + sm
        end_m = eh * 60 + em
        dur = end_m - start_m
        if dur <= 0:
            return "", ""
        daylight = f"{dur // 60}h{dur % 60:02d}m"
        # 日落前 45 分钟到日落为日落黄金时刻
        g_start = max(0, end_m - 45)
        golden = f"{g_start // 60:02d}:{g_start % 60:02d}–{eh:02d}:{em:02d}"
        return daylight, golden
    except Exception:
        return "", ""


def _dew_comfort_label(dew_c: float | None, temp_c: float, hum: int) -> str:
    if dew_c is None:
        if hum >= 85 and temp_c >= 24:
            return "偏闷热"
        if hum <= 30:
            return "偏干燥"
        return "较舒适"
    if dew_c >= 23:
        return "闷热黏腻"
    if dew_c >= 19 and temp_c >= 22:
        return "略闷潮"
    if dew_c <= 2 and hum <= 40:
        return "干冷偏燥"
    if hum <= 30:
        return "空气干燥"
    if hum >= 88:
        return "偏潮湿"
    return "体感清爽"


def _build_life_indices(r: "WeatherReport", caiyun_daily_life: dict | None = None) -> list[dict]:
    """融合彩云原生生活指数 + 物理气象规则，输出全引擎一致的 7 大实用生活指数。"""
    cl = caiyun_daily_life or {}

    def _cy_desc(key: str) -> str:
        arr = cl.get(key)
        if isinstance(arr, list) and arr and isinstance(arr[0], dict):
            return str(arr[0].get("desc") or "").strip()
        return ""

    d0 = r.daily[0] if r.daily else {}
    d1 = r.daily[1] if len(r.daily) > 1 else {}
    tmin = float(d0.get("min_c") if d0 else r.temp_c)
    tmax = float(d0.get("max_c") if d0 else r.temp_c)
    span = max(0.0, tmax - tmin)
    today_rain_prob = int(d0.get("rain_prob") or 0)
    tmr_rain_prob = int(d1.get("rain_prob") or 0)
    uv_peak = max(r.uv_max, r.uv_index)
    is_raining = r.precip_mmh > 0.05 or any(k in r.condition for k in ("雨", "雷", "雪"))
    aqi = r.aqi

    # 1. 穿衣指数
    cy_dress = _cy_desc("dressing")
    f = r.feels_like_c
    if f >= 30:
        d_lvl, d_det = cy_dress or "炎热", "短袖短裤轻薄透气衣物，注意防暑补水"
    elif f >= 24:
        d_lvl, d_det = cy_dress or "温暖", "短袖、薄衬衫或连衣裙，早晚备件薄防晒衣"
    elif f >= 18:
        d_lvl, d_det = cy_dress or "舒适", "长袖 T 恤、薄卫衣或针织开衫，体感惬意"
    elif f >= 12:
        d_lvl, d_det = cy_dress or "偏凉", "夹克、风衣、卫衣叠穿长裤，早晚注意添衣"
    elif f >= 5:
        d_lvl, d_det = cy_dress or "较冷", "厚外套、毛衣或轻薄羽绒服，风大时加围巾"
    else:
        d_lvl, d_det = cy_dress or "寒冷", "厚羽绒服/大衣 + 保暖内衣，注意头部手部防冻"
    if span >= 10:
        d_det += f"（今日温差 {span:.0f}°C，洋葱式叠穿更稳）"
    dress_item = {"key": "dressing", "icon": "🧥", "name": "穿衣", "level": d_lvl, "brief": d_lvl, "detail": d_det}

    # 2. 带伞 / 出行指数
    if is_raining:
        u_lvl, u_det = "必带伞", f"当前有{r.condition}，出门务必带伞并注意路面防滑"
    elif today_rain_prob >= 60:
        u_lvl, u_det = "建议带伞", f"今日降水概率达 {today_rain_prob}%，随身折伞有备无患"
    elif today_rain_prob >= 30:
        u_lvl, u_det = "可备伞", f"偶有阵雨可能（概率 {today_rain_prob}%），长时间在外建议带伞"
    else:
        u_lvl, u_det = "无需带伞", "降水概率低，放心轻装出门"
    umbrella_item = {"key": "umbrella", "icon": "☂️", "name": "带伞", "level": u_lvl, "brief": u_lvl, "detail": u_det}

    # 3. 防晒 / 紫外线指数
    cy_uv = _cy_desc("ultraviolet") or r.uv_desc or _uv_level(uv_peak)
    if uv_peak >= 8:
        uv_det = f"今日峰值 UV {uv_peak:.1f}，正午尽量避晒，涂 SPF50+ 并戴墨镜遮阳帽"
    elif uv_peak >= 5:
        uv_det = f"今日峰值 UV {uv_peak:.1f}，户外建议涂 SPF30+ 防晒霜并备遮阳镜"
    elif uv_peak >= 3:
        uv_det = f"今日峰值 UV {uv_peak:.1f}，日常通勤涂轻薄防晒即可"
    else:
        uv_det = f"紫外线较弱（峰值 {uv_peak:.1f}），无需刻意防晒"
    uv_item = {"key": "uv", "icon": "🧴", "name": "防晒", "level": cy_uv, "brief": cy_uv, "detail": uv_det}

    # 4. 晾晒指数
    if is_raining or today_rain_prob >= 55 or r.humidity_pct >= 88:
        dry_lvl, dry_det = "不宜晾晒", f"湿度 {r.humidity_pct}% 且降水风险偏高，衣服难干建议室内除湿/烘干"
    elif r.humidity_pct >= 72 or r.cloud_cover_pct >= 80 or today_rain_prob >= 30:
        dry_lvl, dry_det = "较不宜", "云层偏厚或空气较潮，可晾轻薄衣物但注意看天及时收"
    elif r.cloud_cover_pct <= 40 and r.humidity_pct <= 60:
        dry_lvl, dry_det = "极适宜", "阳光充足空气干爽，非常适合晒被子与大件衣物"
    else:
        dry_lvl, dry_det = "适宜", "无明显降雨，通风良好适合室外晾晒"
    dry_item = {"key": "drying", "icon": "👕", "name": "晾晒", "level": dry_lvl, "brief": dry_lvl, "detail": dry_det}

    # 5. 洗车指数
    cy_car = _cy_desc("carWashing")
    if is_raining or today_rain_prob >= 50 or tmr_rain_prob >= 50:
        c_lvl, c_det = cy_car or "不宜洗车", "今明两天有雨，洗完易溅泥水，建议等雨停再洗"
    elif r.dust >= 40 or r.wind_scale >= 6:
        c_lvl, c_det = cy_car or "较不宜", "风力较大或有浮尘，洗后易落灰"
    elif today_rain_prob >= 25 or tmr_rain_prob >= 30:
        c_lvl, c_det = cy_car or "较适宜", "短期降水风险不高，但后半程略有零星阵雨可能"
    else:
        c_lvl, c_det = cy_car or "适宜洗车", "未来两天天气晴好无雨，很适合把爱车洗亮"
    car_item = {"key": "car", "icon": "🚗", "name": "洗车", "level": c_lvl, "brief": c_lvl, "detail": c_det}

    # 6. 运动 / 户外指数
    if is_raining or r.wind_scale >= 6:
        sp_lvl = "宜室内"
        if is_raining and r.wind_scale >= 6:
            sp_det = f"当前有{r.condition}且风力偏大（{r.wind_scale}级），建议室内健身或拉伸"
        elif is_raining:
            sp_det = f"当前有{r.condition}，路面湿滑，建议室内健身或拉伸"
        else:
            sp_det = f"风力偏大（{r.wind_scale}级），建议室内健身或拉伸"
    elif aqi >= 150:
        sp_lvl, sp_det = "不宜户外", f"空气质量较差（AQI {aqi}），减少剧烈户外有氧运动"
    elif r.temp_c >= 33 or r.temp_c <= 0:
        sp_lvl, sp_det = "注意防护", "气温较极端，户外运动控制时长并做好补水/热身"
    elif aqi <= 100 and 10 <= r.temp_c <= 27:
        sp_lvl, sp_det = "适宜运动", "气温与空气都很友好，非常适合跑步、骑行或散步"
    else:
        sp_lvl, sp_det = "较适宜", "可适度户外活动，注意补水与节奏控制"
    sport_item = {"key": "sport", "icon": "🏃", "name": "运动", "level": sp_lvl, "brief": sp_lvl, "detail": sp_det}

    # 7. 感冒 / 舒适度指数
    cy_cold = _cy_desc("coldRisk")
    cy_comf = _cy_desc("comfort")
    if span >= 12 or r.temp_c <= 5 or (is_raining and r.temp_c <= 14):
        cd_lvl = cy_cold or "易发"
        cd_det = f"低温或昼夜温差大（{span:.0f}°C），注意颈部保暖与室内通风防感冒"
    elif span >= 8 or r.humidity_pct >= 85:
        cd_lvl = cy_cold or "较易发"
        cd_det = "早晚温差或湿冷感较明显，体质偏弱人群注意适时增减衣物"
    else:
        cd_lvl = cy_cold or "少发"
        cd_det = f"{cy_comf or _dew_comfort_label(r.dew_point_c, r.temp_c, r.humidity_pct)}，不易感冒，保持作息规律即可"
    cold_item = {"key": "cold", "icon": "🤧", "name": "感冒", "level": cd_lvl, "brief": cd_lvl, "detail": cd_det}

    return [dress_item, umbrella_item, uv_item, dry_item, car_item, sport_item, cold_item]


def _summarize_hourly_window(hourly: list[dict], *, prec_now: float, today_prob: int) -> str:
    """基于未来 12–24 小时逐小时数据生成精准降雨/气温窗口提示。"""
    if not hourly:
        if prec_now > 0.1:
            return f"当前有实况降水（{prec_now:.1f} mm/h），出门记得带伞～"
        if today_prob >= 50:
            return f"今日降水概率约 {today_prob}%，建议随身备伞。"
        return f"当前无降水（今日降水概率 {today_prob}%）。"

    win = hourly[:12]
    rain_slots = [h for h in win if int(h.get("rain_prob") or 0) >= 45 or float(h.get("precip_mm") or 0) >= 0.2]
    if rain_slots:
        first_t = str(rain_slots[0].get("time") or "")
        last_t = str(rain_slots[-1].get("time") or "")
        peak_p = max(int(h.get("rain_prob") or 0) for h in rain_slots)
        if prec_now > 0.05:
            if len(rain_slots) == len(win):
                return f"当前有雨（{prec_now:.1f} mm/h），未来 12 小时降水持续（峰值概率 {peak_p}%），出门务必带伞。"
            return f"当前有雨（{prec_now:.1f} mm/h），预计降水延续至 {last_t} 前后（峰值概率 {peak_p}%），之后渐止。"
        if first_t == last_t:
            return f"预计 {first_t} 前后有阵雨（概率 {peak_p}%），出门建议随身带伞。"
        return f"未来 12 小时 {first_t}–{last_t} 有降水窗口（最高概率 {peak_p}%），记得带伞。"

    temps = [float(h.get("temp_c") or 0.0) for h in win]
    if temps:
        diff = temps[-1] - temps[0]
        if diff <= -5.0:
            return f"未来 12 小时无明显降雨，但气温将下降约 {abs(diff):.0f}°C（最低 {min(temps):.0f}°C），晚归记得加衣。"
        if diff >= 5.0:
            return f"未来 12 小时无明显降雨，气温将回升约 {diff:.0f}°C（最高 {max(temps):.0f}°C）。"
    return f"未来 12 小时基本无降水（今日整体降水概率 {today_prob}%），放心出行。"


@dataclass
class WeatherReport:
    city: str
    lng: float
    lat: float
    provider: str  # caiyun | open_meteo
    condition: str
    icon: str
    temp_c: float
    feels_like_c: float
    is_day: bool = True
    humidity_pct: int = 0
    dew_point_c: float | None = None
    wind_kmh: float = 0.0
    wind_gust_kmh: float = 0.0
    wind_dir: str = ""
    wind_scale: int = 0
    wind_scale_desc: str = ""
    pressure_hpa: float = 0.0
    visibility_km: float = 0.0
    cloud_cover_pct: int = -1
    precip_mmh: float = 0.0
    today_precip_mm: float = 0.0
    # 空气质量与辐射
    aqi: int = 0
    aqi_desc: str = ""
    primary_pollutant: str = ""
    pm25: float = 0.0
    pm10: float = 0.0
    o3: float = 0.0
    no2: float = 0.0
    so2: float = 0.0
    co_mg: float = 0.0
    dust: float = 0.0
    uv_index: float = 0.0
    uv_max: float = 0.0
    uv_desc: str = ""
    # 天文与历法
    sunrise: str = ""
    sunset: str = ""
    daylight_str: str = ""
    golden_hour: str = ""
    moon_phase_name: str = ""
    moon_phase_icon: str = ""
    moon_illum_pct: int = 0
    solar_term_hint: str = ""
    # 提醒、预警、逐小时、未来 7 天与 7 大生活指数
    rain_summary: str = ""
    hourly_summary: str = ""
    alerts: list[str] = field(default_factory=list)
    hourly: list[dict] = field(default_factory=list)  # [{time, cond, icon, temp_c, rain_prob, precip_mm, wind_kmh, uv, humidity}]
    daily: list[dict] = field(default_factory=list)   # [{date, cond, icon, min_c, max_c, rain_prob, precip_mm, wind_max_kmh, uv_max, sunrise, sunset}]
    life_indices: list[dict] = field(default_factory=list)


class WeatherError(RuntimeError):
    pass


class WeatherClient:
    """彩云天气 API v2.6（优先）+ Open-Meteo 零配置全维并发引擎。"""

    def __init__(
        self,
        *,
        caiyun_token: str = "",
        caiyun_api_base: str = "https://api.caiyunapp.com",
        proxy_url: str = "",
        timeout_sec: float = 10.0,
    ):
        self.caiyun_token = str(caiyun_token or "").strip()
        self.caiyun_api_base = str(caiyun_api_base or "https://api.caiyunapp.com").strip().rstrip("/")
        self.proxy_url = str(proxy_url or "").strip()
        self.timeout_sec = max(4.0, float(timeout_sec))
        self._ctx = ssl.create_default_context()
        self._geo_cache: dict[str, tuple[float, tuple[float, float, str]]] = {}
        self._weather_cache: dict[str, tuple[float, WeatherReport]] = {}

    def _get_json(self, url: str, *, allow_proxy_fallback: bool = True) -> dict:
        attempts: list[dict[str, str]] = [{}]
        if allow_proxy_fallback and self.proxy_url:
            attempts.append({"http": self.proxy_url, "https": self.proxy_url})
        last_err: Exception | None = None
        for proxies in attempts:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler(proxies),
                urllib.request.HTTPSHandler(context=self._ctx),
            )
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "ChaiChaiWeather/2.0"})
            try:
                with opener.open(req, timeout=self.timeout_sec) as resp:
                    data = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))
                if isinstance(data, dict):
                    return data
            except urllib.error.HTTPError as exc:
                last_err = WeatherError(f"HTTP {exc.code}")
                if exc.code in {401, 403, 404}:
                    break
            except Exception as exc:
                last_err = exc
        raise WeatherError(f"天气服务连接失败（{last_err or 'timeout'}）")

    def resolve_city(self, city_query: str) -> tuple[float, float, str]:
        raw = str(city_query or "").strip()
        if not raw:
            raise WeatherError("请告诉我你想查的城市或区县名（例如：泉州、丰泽区、北京朝阳、义乌）。")

        builtin = resolve_cn_region(raw)
        if builtin is not None:
            return builtin

        clean = raw.rstrip("市省区县").strip() or raw
        if clean in _CITY_COORDS:
            return _CITY_COORDS[clean]
        if raw in _CITY_COORDS:
            return _CITY_COORDS[raw]

        now = time.time()
        ck = raw.lower()
        hit = self._geo_cache.get(ck)
        if hit and now < hit[0]:
            return hit[1]

        qs = urllib.parse.urlencode({"name": raw[:60], "count": "3", "language": "zh", "format": "json"})
        data = self._get_json(f"https://geocoding-api.open-meteo.com/v1/search?{qs}")
        results = data.get("results") or []
        if not results and clean != raw:
            qs2 = urllib.parse.urlencode({"name": clean[:60], "count": "3", "language": "zh", "format": "json"})
            data = self._get_json(f"https://geocoding-api.open-meteo.com/v1/search?{qs2}")
            results = data.get("results") or []
        if not results:
            raise WeatherError(f"没找到「{raw}」，全国所有地级市、县级市和区县都已内置，试试「泉州」「丰泽区」「北京朝阳」「义乌」或海外城市名。")
        top = results[0]
        lng = float(top["longitude"])
        lat = float(top["latitude"])
        name = str(top.get("name") or raw).strip()
        admin1 = str(top.get("admin1") or "").strip()
        disp = f"{name}（{admin1}）" if (admin1 and admin1 != name and len(name) <= 4) else name
        res = (lng, lat, disp)
        self._geo_cache[ck] = (now + 86400, res)
        return res

    def _fetch_caiyun(self, lng: float, lat: float, city_name: str) -> WeatherReport:
        token = urllib.parse.quote(self.caiyun_token, safe="")
        base = self.caiyun_api_base.rstrip("/")
        url = f"{base}/v2.6/{token}/{lng:.4f},{lat:.4f}/weather?dailysteps=7&hourlysteps=24&alert=true&unit=metric:v2"
        data = self._get_json(url)
        if data.get("status") != "ok":
            raise WeatherError(f"彩云接口返回异常：{data.get('error') or data.get('status')}")
        res = data.get("result") or {}
        rt = res.get("realtime") or {}
        sky = str(rt.get("skycon") or "")
        cond, icon = _CAIYUN_SKYCON.get(sky, (sky or "多云", "🌤️"))
        is_day = not sky.endswith("_NIGHT")
        temp = float(rt.get("temperature") or 0.0)
        feels = float(rt.get("apparent_temperature") if rt.get("apparent_temperature") is not None else temp)
        hum = int(round(float(rt.get("humidity") or 0.0) * 100))
        wind = rt.get("wind") or {}
        wind_spd = float(wind.get("speed") or 0.0)
        wind_dir = _wind_dir_zh(float(wind.get("direction") or 0.0))
        w_scale, w_scale_desc = _beaufort_scale(wind_spd)
        pressure_raw = float(rt.get("pressure") or 0.0)
        pressure_hpa = pressure_raw / 100.0 if pressure_raw > 2000 else pressure_raw
        vis_km = float(rt.get("visibility") or 0.0)
        cloud_raw = rt.get("cloudrate")
        cloud_pct = int(round(float(cloud_raw) * 100)) if cloud_raw is not None else -1
        prec_local = ((rt.get("precipitation") or {}).get("local") or {})
        prec_mmh = float(prec_local.get("intensity") or 0.0)
        # 估算露点（Magnus 公式）
        dew_c: float | None = None
        if 1 <= hum <= 100:
            a, b = 17.27, 237.7
            gamma = (a * temp / (b + temp)) + math.log(hum / 100.0)
            dew_c = round((b * gamma) / (a - gamma), 1)

        aq = rt.get("air_quality") or {}
        aqi_obj = aq.get("aqi") if isinstance(aq.get("aqi"), dict) else {}
        aqi_chn = int(round(float(aqi_obj.get("chn") or 0)))
        aqi_desc = str(((aq.get("description") or {}).get("chn")) or _aqi_level(aqi_chn))
        pm25 = float(aq.get("pm25") or 0.0)
        pm10 = float(aq.get("pm10") or 0.0)
        o3 = float(aq.get("o3") or 0.0)
        no2 = float(aq.get("no2") or 0.0)
        so2 = float(aq.get("so2") or 0.0)
        co_mg = float(aq.get("co") or 0.0)
        uv_obj = ((rt.get("life_index") or {}).get("ultraviolet") or {})
        uv_idx = float(uv_obj.get("index") or 0.0)
        uv_desc = str(uv_obj.get("desc") or _uv_level(uv_idx))

        minutely = res.get("minutely") or {}
        rain_desc = str(minutely.get("description") or "").strip()
        hourly_raw = res.get("hourly") or {}
        hourly_desc = str(hourly_raw.get("description") or "").strip()
        if not rain_desc and res.get("forecast_keypoint"):
            rain_desc = str(res["forecast_keypoint"]).strip()

        # 解析逐小时（最多 24 小时）
        h_temps = hourly_raw.get("temperature") or []
        h_skys = hourly_raw.get("skycon") or []
        h_precs = hourly_raw.get("precipitation") or []
        h_winds = hourly_raw.get("wind") or []
        h_hums = hourly_raw.get("humidity") or []
        hourly_list: list[dict] = []
        for idx, t_item in enumerate(h_temps[:24]):
            t_str = _parse_hhmm(str(t_item.get("datetime") or ""))
            sc = str(h_skys[idx].get("value") or "") if idx < len(h_skys) else ""
            hc, hi = _CAIYUN_SKYCON.get(sc, ("多云", "⛅"))
            hp = int(round(float(h_precs[idx].get("probability") or 0))) if idx < len(h_precs) else 0
            hv = float(h_precs[idx].get("value") or 0.0) if idx < len(h_precs) else 0.0
            hw = float(h_winds[idx].get("speed") or 0.0) if idx < len(h_winds) else 0.0
            hh = int(round(float(h_hums[idx].get("value") or 0.0) * 100)) if idx < len(h_hums) else hum
            hourly_list.append({
                "time": t_str,
                "cond": hc,
                "icon": hi,
                "temp_c": float(t_item.get("value") or temp),
                "rain_prob": hp,
                "precip_mm": hv,
                "wind_kmh": hw,
                "uv": 0.0,
                "humidity": hh,
            })

        alerts: list[str] = []
        for al in ((res.get("alert") or {}).get("content") or [])[:3]:
            if isinstance(al, dict):
                t = str(al.get("title") or "").strip()
                if t:
                    alerts.append(t)

        daily_raw = res.get("daily") or {}
        temps = daily_raw.get("temperature") or []
        skys = daily_raw.get("skycon_08h_20h") or daily_raw.get("skycon") or []
        precs = daily_raw.get("precipitation") or []
        winds_d = daily_raw.get("wind") or []
        astros = daily_raw.get("astro") or []
        life_daily = daily_raw.get("life_index") or {}
        uv_daily = life_daily.get("ultraviolet") or []
        daily_list: list[dict] = []
        for idx, t_item in enumerate(temps[:7]):
            d_str = str(t_item.get("date") or "")[:10]
            s_code = str(skys[idx].get("value") or "") if idx < len(skys) else ""
            d_cond, d_icon = _CAIYUN_SKYCON.get(s_code, ("多云", "⛅"))
            prob = int(round(float(precs[idx].get("probability") or 0))) if idx < len(precs) else 0
            p_sum = float(precs[idx].get("avg") or 0.0) * 24.0 if idx < len(precs) else 0.0
            w_max = float(((winds_d[idx].get("max") or {}).get("speed")) or 0.0) if idx < len(winds_d) else 0.0
            astro_i = astros[idx] if idx < len(astros) else {}
            sr = _parse_hhmm(str((astro_i.get("sunrise") or {}).get("time") or ""))
            ss = _parse_hhmm(str((astro_i.get("sunset") or {}).get("time") or ""))
            uv_m = float(uv_daily[idx].get("index") or 0.0) if idx < len(uv_daily) else 0.0
            daily_list.append({
                "date": d_str,
                "cond": d_cond,
                "icon": d_icon,
                "min_c": float(t_item.get("min") or 0.0),
                "max_c": float(t_item.get("max") or 0.0),
                "rain_prob": prob,
                "precip_mm": round(p_sum, 1),
                "wind_max_kmh": w_max,
                "uv_max": uv_m,
                "sunrise": sr,
                "sunset": ss,
            })

        sunrise = daily_list[0]["sunrise"] if daily_list else ""
        sunset = daily_list[0]["sunset"] if daily_list else ""
        daylight_s, golden_s = _calc_daylight_and_golden(sunrise, sunset)
        moon_name, moon_icon, moon_pct = _calc_moon_phase()
        uv_max_today = daily_list[0]["uv_max"] if daily_list else uv_idx
        today_precip = daily_list[0]["precip_mm"] if daily_list else 0.0

        rep = WeatherReport(
            city=city_name, lng=lng, lat=lat, provider="caiyun",
            condition=cond, icon=icon, temp_c=temp, feels_like_c=feels, is_day=is_day,
            humidity_pct=hum, dew_point_c=dew_c,
            wind_kmh=wind_spd, wind_gust_kmh=0.0, wind_dir=wind_dir,
            wind_scale=w_scale, wind_scale_desc=w_scale_desc,
            pressure_hpa=pressure_hpa, visibility_km=vis_km, cloud_cover_pct=cloud_pct,
            precip_mmh=prec_mmh, today_precip_mm=today_precip,
            aqi=aqi_chn, aqi_desc=aqi_desc,
            primary_pollutant=_calc_primary_pollutant(aqi=aqi_chn, pm25=pm25, pm10=pm10, o3=o3, no2=no2, so2=so2, co_mg=co_mg),
            pm25=pm25, pm10=pm10, o3=o3, no2=no2, so2=so2, co_mg=co_mg,
            uv_index=uv_idx, uv_max=max(uv_max_today, uv_idx), uv_desc=uv_desc,
            sunrise=sunrise, sunset=sunset, daylight_str=daylight_s, golden_hour=golden_s,
            moon_phase_name=moon_name, moon_phase_icon=moon_icon, moon_illum_pct=moon_pct,
            solar_term_hint=_calc_solar_term_hint(),
            rain_summary=rain_desc, hourly_summary=hourly_desc,
            alerts=alerts, hourly=hourly_list, daily=daily_list,
        )
        rep.life_indices = _build_life_indices(rep, caiyun_daily_life=life_daily)
        return rep

    def _fetch_open_meteo(self, lng: float, lat: float, city_name: str) -> WeatherReport:
        qs = urllib.parse.urlencode({
            "latitude": f"{lat:.4f}",
            "longitude": f"{lng:.4f}",
            "current": (
                "temperature_2m,apparent_temperature,relative_humidity_2m,dew_point_2m,"
                "is_day,weather_code,cloud_cover,pressure_msl,visibility,"
                "wind_speed_10m,wind_gusts_10m,wind_direction_10m,precipitation"
            ),
            "hourly": "temperature_2m,weather_code,precipitation_probability,precipitation,uv_index,wind_speed_10m,relative_humidity_2m",
            "daily": (
                "weather_code,temperature_2m_max,temperature_2m_min,"
                "precipitation_probability_max,precipitation_sum,sunrise,sunset,"
                "uv_index_max,wind_speed_10m_max"
            ),
            "forecast_days": "7",
            "timezone": "Asia/Shanghai",
        })
        aq_qs = urllib.parse.urlencode({
            "latitude": f"{lat:.4f}",
            "longitude": f"{lng:.4f}",
            "current": "us_aqi,european_aqi,pm2_5,pm10,carbon_monoxide,nitrogen_dioxide,sulphur_dioxide,ozone,dust,uv_index",
            "timezone": "Asia/Shanghai",
        })
        fc_url = f"https://api.open-meteo.com/v1/forecast?{qs}"
        aq_url = f"https://air-quality-api.open-meteo.com/v1/air-quality?{aq_qs}"

        # 并行拉取气象预报与空气质量，整体响应时间减半
        aq_data: dict = {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_fc = pool.submit(self._get_json, fc_url)
            f_aq = pool.submit(self._get_json, aq_url)
            data = f_fc.result()
            try:
                aq_data = f_aq.result()
            except Exception:
                aq_data = {}

        cur = data.get("current") or {}
        is_day = bool(int(cur.get("is_day") if cur.get("is_day") is not None else 1))
        wcode = int(cur.get("weather_code") or 0)
        cond, icon = _wmo_to_cond_icon(wcode, is_day=is_day)
        temp = float(cur.get("temperature_2m") or 0.0)
        feels = float(cur.get("apparent_temperature") if cur.get("apparent_temperature") is not None else temp)
        hum = int(round(float(cur.get("relative_humidity_2m") or 0)))
        dew_raw = cur.get("dew_point_2m")
        dew_c = round(float(dew_raw), 1) if dew_raw is not None else None
        wspd = float(cur.get("wind_speed_10m") or 0.0)
        wgust = float(cur.get("wind_gusts_10m") or 0.0)
        wdir = _wind_dir_zh(float(cur.get("wind_direction_10m") or 0.0))
        w_scale, w_scale_desc = _beaufort_scale(wspd)
        pressure_hpa = float(cur.get("pressure_msl") or 0.0)
        vis_m = float(cur.get("visibility") or 0.0)
        vis_km = round(vis_m / 1000.0, 1) if vis_m > 0 else 0.0
        cloud_raw = cur.get("cloud_cover")
        cloud_pct = int(round(float(cloud_raw))) if cloud_raw is not None else -1
        prec_now = float(cur.get("precipitation") or 0.0)

        # 解析空气质量 6 项指标 + 沙尘 + 实时 UV
        aq_cur = aq_data.get("current") or {}
        aqi = int(round(float(aq_cur.get("us_aqi") or 0)))
        pm25 = float(aq_cur.get("pm2_5") or 0.0)
        pm10 = float(aq_cur.get("pm10") or 0.0)
        o3 = float(aq_cur.get("ozone") or 0.0)
        no2 = float(aq_cur.get("nitrogen_dioxide") or 0.0)
        so2 = float(aq_cur.get("sulphur_dioxide") or 0.0)
        co_ug = float(aq_cur.get("carbon_monoxide") or 0.0)
        co_mg = round(co_ug / 1000.0, 2) if co_ug > 0 else 0.0
        dust = float(aq_cur.get("dust") or 0.0)
        uv_now = float(aq_cur.get("uv_index") or 0.0)

        # 解析未来 7 天
        d_obj = data.get("daily") or {}
        dates = d_obj.get("time") or []
        codes = d_obj.get("weather_code") or []
        tmaxs = d_obj.get("temperature_2m_max") or []
        tmins = d_obj.get("temperature_2m_min") or []
        probs = d_obj.get("precipitation_probability_max") or []
        psums = d_obj.get("precipitation_sum") or []
        sunrises = d_obj.get("sunrise") or []
        sunsets = d_obj.get("sunset") or []
        uv_maxs = d_obj.get("uv_index_max") or []
        w_maxs = d_obj.get("wind_speed_10m_max") or []
        daily_list: list[dict] = []
        for i, d_str in enumerate(dates[:7]):
            dc = int(codes[i]) if i < len(codes) else 0
            d_cond, d_icon = _wmo_to_cond_icon(dc, is_day=True)
            daily_list.append({
                "date": str(d_str)[:10],
                "cond": d_cond,
                "icon": d_icon,
                "min_c": float(tmins[i]) if i < len(tmins) else temp,
                "max_c": float(tmaxs[i]) if i < len(tmaxs) else temp,
                "rain_prob": int(round(float(probs[i] or 0))) if i < len(probs) else 0,
                "precip_mm": round(float(psums[i] or 0.0), 1) if i < len(psums) else 0.0,
                "wind_max_kmh": float(w_maxs[i] or 0.0) if i < len(w_maxs) else 0.0,
                "uv_max": float(uv_maxs[i] or 0.0) if i < len(uv_maxs) else 0.0,
                "sunrise": _parse_hhmm(str(sunrises[i])) if i < len(sunrises) else "",
                "sunset": _parse_hhmm(str(sunsets[i])) if i < len(sunsets) else "",
            })

        # 截取从当前小时起的未来 24 小时逐小时数据
        h_obj = data.get("hourly") or {}
        h_times = h_obj.get("time") or []
        h_temps = h_obj.get("temperature_2m") or []
        h_codes = h_obj.get("weather_code") or []
        h_probs = h_obj.get("precipitation_probability") or []
        h_precs = h_obj.get("precipitation") or []
        h_uvs = h_obj.get("uv_index") or []
        h_winds = h_obj.get("wind_speed_10m") or []
        h_hums = h_obj.get("relative_humidity_2m") or []
        cur_time_prefix = str(cur.get("time") or "")[:13]  # YYYY-MM-DDTHH
        start_idx = 0
        if cur_time_prefix:
            for idx, ht in enumerate(h_times):
                if str(ht)[:13] >= cur_time_prefix:
                    start_idx = idx
                    break
        sunrise = daily_list[0]["sunrise"] if daily_list else ""
        sunset = daily_list[0]["sunset"] if daily_list else ""
        sr_h = int(sunrise[:2]) if len(sunrise) >= 2 and sunrise[:2].isdigit() else 6
        ss_h = int(sunset[:2]) if len(sunset) >= 2 and sunset[:2].isdigit() else 18

        hourly_list: list[dict] = []
        for idx in range(start_idx, min(len(h_times), start_idx + 24)):
            t_full = str(h_times[idx])
            hhmm = _parse_hhmm(t_full)
            hr_int = int(hhmm[:2]) if len(hhmm) >= 2 and hhmm[:2].isdigit() else 12
            hc, hi = _wmo_to_cond_icon(int(h_codes[idx]) if idx < len(h_codes) else 0, is_day=(sr_h <= hr_int < ss_h))
            hourly_list.append({
                "time": hhmm,
                "cond": hc,
                "icon": hi,
                "temp_c": float(h_temps[idx]) if idx < len(h_temps) else temp,
                "rain_prob": int(round(float(h_probs[idx] or 0))) if idx < len(h_probs) else 0,
                "precip_mm": round(float(h_precs[idx] or 0.0), 1) if idx < len(h_precs) else 0.0,
                "wind_kmh": float(h_winds[idx] or 0.0) if idx < len(h_winds) else wspd,
                "uv": float(h_uvs[idx] or 0.0) if idx < len(h_uvs) else 0.0,
                "humidity": int(round(float(h_hums[idx] or hum))) if idx < len(h_hums) else hum,
            })

        if uv_now <= 0 and hourly_list:
            uv_now = float(hourly_list[0].get("uv") or 0.0)

        today_prob = daily_list[0]["rain_prob"] if daily_list else 0
        today_precip = daily_list[0]["precip_mm"] if daily_list else 0.0
        uv_max_today = max(float(daily_list[0]["uv_max"]) if daily_list else 0.0, uv_now)
        daylight_s, golden_s = _calc_daylight_and_golden(sunrise, sunset)
        moon_name, moon_icon, moon_pct = _calc_moon_phase()
        rain_tip = _summarize_hourly_window(hourly_list, prec_now=prec_now, today_prob=today_prob)

        # 低能见度/大风/沙尘自动安全提醒
        alerts: list[str] = []
        if vis_km > 0 and vis_km < 2.0:
            alerts.append(f"当前能见度偏低（{vis_km:.1f} km），驾车与出行注意减速慢行")
        if w_scale >= 7 or wgust >= 62.0:
            alerts.append(f"阵风强劲（风力 {w_scale} 级，阵风 {wgust:.0f} km/h），外出注意远离广告牌与高空坠物")
        if dust >= 80.0:
            alerts.append(f"空气沙尘偏高（{dust:.0f} μg/m³），建议佩戴口罩并关窗")

        rep = WeatherReport(
            city=city_name, lng=lng, lat=lat, provider="open_meteo",
            condition=cond, icon=icon, temp_c=temp, feels_like_c=feels, is_day=is_day,
            humidity_pct=hum, dew_point_c=dew_c,
            wind_kmh=wspd, wind_gust_kmh=wgust, wind_dir=wdir,
            wind_scale=w_scale, wind_scale_desc=w_scale_desc,
            pressure_hpa=pressure_hpa, visibility_km=vis_km, cloud_cover_pct=cloud_pct,
            precip_mmh=prec_now, today_precip_mm=today_precip,
            aqi=aqi, aqi_desc=_aqi_level(aqi),
            primary_pollutant=_calc_primary_pollutant(aqi=aqi, pm25=pm25, pm10=pm10, o3=o3, no2=no2, so2=so2, co_mg=co_mg),
            pm25=pm25, pm10=pm10, o3=o3, no2=no2, so2=so2, co_mg=co_mg, dust=dust,
            uv_index=uv_now, uv_max=uv_max_today, uv_desc=_uv_level(uv_max_today),
            sunrise=sunrise, sunset=sunset, daylight_str=daylight_s, golden_hour=golden_s,
            moon_phase_name=moon_name, moon_phase_icon=moon_icon, moon_illum_pct=moon_pct,
            solar_term_hint=_calc_solar_term_hint(),
            rain_summary=rain_tip, alerts=alerts, hourly=hourly_list, daily=daily_list,
        )
        rep.life_indices = _build_life_indices(rep)
        return rep

    def fetch_weather(self, city_query: str, *, force_refresh: bool = False) -> WeatherReport:
        lng, lat, city_name = self.resolve_city(city_query)
        mode = "cy" if self.caiyun_token else "om"
        ck = f"{mode}:{lng:.3f},{lat:.3f}"
        now = time.time()
        if not force_refresh:
            hit = self._weather_cache.get(ck)
            if hit and now < hit[0]:
                return hit[1]

        report: WeatherReport | None = None
        if self.caiyun_token:
            try:
                report = self._fetch_caiyun(lng, lat, city_name)
            except Exception as exc:
                log.warning("Caiyun weather failed for %s, falling back to Open-Meteo: %s", city_name, exc)
        if report is None:
            report = self._fetch_open_meteo(lng, lat, city_name)

        if len(self._weather_cache) > 128:
            self._weather_cache.clear()
        self._weather_cache[ck] = (now + 300.0, report)
        return report


def _clothing_tip(r: WeatherReport) -> str:
    if any(k in r.condition for k in ("雨", "雷")):
        return "外面有雨，出门别忘带伞；宅家窝着追部高分好片也超舒服～"
    if "雪" in r.condition:
        return "下雪天路面湿滑记得保暖防滑，配杯热饮追剧最惬意～"
    if r.temp_c >= 31:
        return "气温偏高注意防晒补水，吹空调看大片最爽。"
    if r.temp_c <= 8:
        return "天气偏冷注意添衣保暖，别着凉啦。"
    return "整体体感蛮舒服的，出门溜达或在家看片都合适～"


def _ensure_life_indices(r: WeatherReport) -> list[dict]:
    return r.life_indices if r.life_indices else _build_life_indices(r)


def _format_weekly_trend(daily: list[dict]) -> str:
    if len(daily) < 3:
        return ""
    maxs = [float(d.get("max_c") or 0.0) for d in daily[:7]]
    mins = [float(d.get("min_c") or 0.0) for d in daily[:7]]
    rainy_days = sum(1 for d in daily[:7] if int(d.get("rain_prob") or 0) >= 50)
    hi_val = max(maxs)
    lo_val = min(mins)
    parts = [f"未来 {len(daily[:7])} 天气温区间 {lo_val:.0f}°~{hi_val:.0f}°C"]
    # 检测显著降温/升温拐点
    for i in range(1, min(len(daily), 7)):
        delta = maxs[i] - maxs[i - 1]
        if delta <= -5.0:
            parts.append(f"{daily[i]['date'][5:]} 起明显降温（直降 {abs(delta):.0f}°C）")
            break
        if delta >= 5.0:
            parts.append(f"{daily[i]['date'][5:]} 起明显回暖（升温 {delta:.0f}°C）")
            break
    if rainy_days >= 3:
        parts.append(f"多雨（约 {rainy_days} 天有降水）")
    elif rainy_days == 0:
        parts.append("整体晴好少雨")
    return " · ".join(parts)


def format_weather_html(r: WeatherReport, *, view: str = "now", show_forecast: bool = False) -> str:
    """渲染四视图 Telegram 富文本气象卡片：now（实况总览）/ hourly（逐小时）/ forecast（未来7天）/ life（空气与生活）。"""
    eff_view = view if view in {"now", "hourly", "forecast", "life"} else "now"
    if show_forecast and eff_view == "now":
        eff_view = "forecast"

    src_lbl = "彩云天气 v2.6" if r.provider == "caiyun" else "Open-Meteo 实时气象"
    now_dt = datetime.now(_BJT)
    now_s = now_dt.strftime("%m-%d %H:%M")
    w_scale = r.wind_scale if (r.wind_scale > 0 or r.wind_kmh <= 1.0) else _beaufort_scale(r.wind_kmh)[0]
    w_label = r.wind_scale_desc or _beaufort_scale(r.wind_kmh)[1]
    gust_s = f"（阵风 {r.wind_gust_kmh:.0f}）" if r.wind_gust_kmh >= max(15.0, r.wind_kmh + 6.0) else ""
    d0 = r.daily[0] if r.daily else None
    d1 = r.daily[1] if len(r.daily) > 1 else None
    life = _ensure_life_indices(r)

    view_titles = {
        "now": "",
        "hourly": " · 逐小时预报",
        "forecast": " · 未来 7 天预报",
        "life": " · 空气与生活详情",
    }
    lines = [
        f"<b>{r.icon} {html_escape(r.city)} · {html_escape(r.condition)} {r.temp_c:.1f}°C</b>{view_titles[eff_view]}",
    ]

    # ---------- 视图 1：实况总览（信息饱满且一屏清爽） ----------
    if eff_view == "now":
        range_s = f" · 今日 {d0['min_c']:.0f}°~{d0['max_c']:.0f}°C" if d0 else ""
        lines.append(f"🌡️ 体感 <b>{r.feels_like_c:.1f}°C</b>{range_s}")
        lines.append(
            f"💧 湿度 <b>{r.humidity_pct}%</b>"
            + (f"（露点 {r.dew_point_c:.0f}°C · {_dew_comfort_label(r.dew_point_c, r.temp_c, r.humidity_pct)}）" if r.dew_point_c is not None else "")
            + f" · 🍃 {html_escape(r.wind_dir)} {w_scale}级（{r.wind_kmh:.0f} km/h）{gust_s}"
        )

        # 大气专业指标一行
        atmo_parts: list[str] = []
        if r.pressure_hpa > 0:
            atmo_parts.append(f"气压 {r.pressure_hpa:.0f} hPa")
        if r.visibility_km > 0:
            atmo_parts.append(f"能见度 {r.visibility_km:.1f} km")
        if r.cloud_cover_pct >= 0:
            atmo_parts.append(f"云量 {r.cloud_cover_pct}%")
        if r.today_precip_mm >= 0.2:
            atmo_parts.append(f"今日雨量 {r.today_precip_mm:.1f} mm")
        if atmo_parts:
            lines.append("🧭 " + " · ".join(atmo_parts))

        # 空气质量 + 紫外线一行
        env_parts: list[str] = []
        if r.aqi > 0:
            pm_seg = f" · PM2.5 {r.pm25:.0f}" if r.pm25 > 0 else ""
            pm10_seg = f" · PM10 {r.pm10:.0f}" if r.pm10 > 0 else ""
            env_parts.append(f"AQI <b>{r.aqi}</b>（{html_escape(r.aqi_desc)}）{pm_seg}{pm10_seg}")
        if r.uv_desc or r.uv_max > 0:
            uv_v = f" {r.uv_max:.1f}" if r.uv_max > 0 else ""
            env_parts.append(f"紫外线 {html_escape(r.uv_desc or _uv_level(r.uv_max))}{uv_v}")
        if env_parts:
            lines.append("🌿 " + " · ".join(env_parts))

        # 日出日落 + 白昼 + 月相 + 节气一行
        astro_parts: list[str] = []
        if r.sunrise and r.sunset:
            dl = f"（{r.daylight_str}）" if r.daylight_str else ""
            astro_parts.append(f"🌅 {r.sunrise}  🌇 {r.sunset}{dl}")
        if r.moon_phase_name:
            astro_parts.append(f"{r.moon_phase_icon} {r.moon_phase_name} {r.moon_illum_pct}%")
        if r.solar_term_hint:
            astro_parts.append(r.solar_term_hint)
        if astro_parts:
            lines.append(" · ".join(astro_parts))

        if r.alerts:
            lines.append("")
            for al in r.alerts[:2]:
                lines.append(f"⚠️ <b>气象提醒</b>：{html_escape(al)}")

        if r.rain_summary or r.hourly_summary:
            lines.append("")
            tip = r.rain_summary or r.hourly_summary
            lines.append(f"<blockquote>{html_escape(tip)}</blockquote>")

        # 精选 6 项生活指数紧凑两列速览
        if life:
            lines.append("")
            lines.append("<b>🧭 生活指数</b>")
            pairs = [
                (life[0], life[1]),  # 穿衣 | 带伞
                (life[3], life[4]),  # 晾晒 | 洗车
                (life[5], life[2]),  # 运动 | 防晒
            ]
            for a, b in pairs:
                lines.append(
                    f"• {a['icon']} {a['name']}：<b>{html_escape(a['level'])}</b>"
                    f"  ｜  {b['icon']} {b['name']}：<b>{html_escape(b['level'])}</b>"
                )

        if d1:
            p1 = f" · 降水{d1['rain_prob']}%" if int(d1.get("rain_prob") or 0) >= 20 else ""
            lines.append("")
            lines.append(
                f"📆 明日预告：{d1['icon']} {html_escape(d1['cond'])} "
                f"<b>{d1['min_c']:.0f}°~{d1['max_c']:.0f}°C</b>{p1}"
            )

        lines.append(f"\n<i>{_clothing_tip(r)}</i>")

    # ---------- 视图 2：逐小时预报（未来 24 小时逐 2h 精准走势） ----------
    elif eff_view == "hourly":
        lines.append(f"<i>体感 {r.feels_like_c:.1f}°C · 湿度 {r.humidity_pct}% · {html_escape(r.wind_dir)} {w_scale}级（{w_label}）</i>")
        if r.rain_summary or r.hourly_summary:
            lines.append("")
            lines.append(f"<blockquote>{html_escape(r.rain_summary or r.hourly_summary)}</blockquote>")
        if r.hourly:
            lines.append("")
            lines.append("<b>🕒 未来 24 小时趋势（每 2 小时）</b>")
            # 抽样：第 0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22 共 12 档
            slots = r.hourly[0:24:2][:10]
            for idx, h in enumerate(slots):
                t_lbl = "现在" if idx == 0 else str(h.get("time") or "")
                rp = int(h.get("rain_prob") or 0)
                pmm = float(h.get("precip_mm") or 0.0)
                rain_s = f" · 💧{rp}%" + (f"({pmm:.1f}mm)" if pmm >= 0.2 else "") if (rp >= 15 or pmm >= 0.2) else ""
                w_lv, _ = _beaufort_scale(float(h.get("wind_kmh") or 0.0))
                lines.append(
                    f"• <code>{html_escape(t_lbl):>5}</code>  {h['icon']} <b>{h['temp_c']:>4.0f}°C</b>  "
                    f"{html_escape(h['cond'])} · {w_lv}级风{rain_s}"
                )
        else:
            lines.append("\n<i>当前数据源暂未返回逐小时数据。</i>")

    # ---------- 视图 3：未来 7 天预报 ----------
    elif eff_view == "forecast":
        trend = _format_weekly_trend(r.daily)
        if trend:
            lines.append(f"<blockquote>{html_escape(trend)}</blockquote>")
        if r.daily:
            lines.append("")
            lines.append(f"<b>📅 未来 {len(r.daily[:7])} 天预报</b>")
            wds = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
            for idx, d in enumerate(r.daily[:7]):
                d_str = str(d.get("date") or "")
                tag = "今天" if idx == 0 else ("明天" if idx == 1 else "")
                if not tag and len(d_str) == 10:
                    try:
                        tag = wds[datetime.strptime(d_str, "%Y-%m-%d").weekday()]
                    except Exception:
                        tag = d_str[5:]
                prob = int(d.get("rain_prob") or 0)
                pmm = float(d.get("precip_mm") or 0.0)
                prob_s = f" · 💧{prob}%" + (f"({pmm:.0f}mm)" if pmm >= 2.0 else "") if prob >= 20 else ""
                wmax = float(d.get("wind_max_kmh") or 0.0)
                w_s = f" · {_beaufort_scale(wmax)[0]}级风" if wmax >= 20.0 else ""
                lines.append(
                    f"• <code>{html_escape(d_str[5:])}</code> {tag}  {d['icon']} {html_escape(d['cond'])}  "
                    f"<b>{d['min_c']:.0f}°~{d['max_c']:.0f}°C</b>{prob_s}{w_s}"
                )
        if r.sunrise and r.sunset:
            lines.append("")
            lines.append(f"🌅 今日日出 {r.sunrise} · 🌇 日落 {r.sunset}" + (f"（白昼 {r.daylight_str}）" if r.daylight_str else ""))

    # ---------- 视图 4：空气质量 6 项明细 + 7 大生活详情 + 天文 ----------
    elif eff_view == "life":
        lines.append("")
        if r.aqi > 0:
            lines.append(
                f"<b>🌿 空气质量：AQI {r.aqi}（{html_escape(r.aqi_desc)}）</b>"
                + (f" · 首要污染物：{html_escape(r.primary_pollutant)}" if r.primary_pollutant else "")
            )
            poll_row1 = []
            if r.pm25 > 0:
                poll_row1.append(f"PM2.5 <code>{r.pm25:.1f}</code>")
            if r.pm10 > 0:
                poll_row1.append(f"PM10 <code>{r.pm10:.1f}</code>")
            if r.o3 > 0:
                poll_row1.append(f"O₃ <code>{r.o3:.0f}</code>")
            poll_row2 = []
            if r.no2 > 0:
                poll_row2.append(f"NO₂ <code>{r.no2:.1f}</code>")
            if r.so2 > 0:
                poll_row2.append(f"SO₂ <code>{r.so2:.1f}</code>")
            if r.co_mg > 0:
                poll_row2.append(f"CO <code>{r.co_mg:.2f}mg</code>")
            if r.dust > 1.0:
                poll_row2.append(f"沙尘 <code>{r.dust:.0f}</code>")
            if poll_row1:
                lines.append("• " + "  ·  ".join(poll_row1) + " μg/m³")
            if poll_row2:
                lines.append("• " + "  ·  ".join(poll_row2))
        else:
            lines.append("<b>🌿 空气质量</b>：暂未获取到实时污染物数据")

        # 7 大生活指数完整说明
        if life:
            lines.append("")
            lines.append("<b>🧭 7 大生活建议</b>")
            for item in life:
                lines.append(f"• {item['icon']} <b>{item['name']} · {html_escape(item['level'])}</b>：{html_escape(item['detail'])}")

        # 天文与大气细节
        lines.append("")
        lines.append("<b>🌙 天文与大气</b>")
        if r.sunrise and r.sunset:
            gh = f" · 黄金时刻 {r.golden_hour}" if r.golden_hour else ""
            dl = f"（白昼 {r.daylight_str}）" if r.daylight_str else ""
            lines.append(f"• 🌅 日出 {r.sunrise} / 🌇 日落 {r.sunset}{dl}{gh}")
        if r.moon_phase_name:
            st_s = f" · {r.solar_term_hint}" if r.solar_term_hint else ""
            lines.append(f"• {r.moon_phase_icon} 月相：{r.moon_phase_name}（亮面 {r.moon_illum_pct}%）{st_s}")
        atmo_detail = [f"风力 {html_escape(r.wind_dir)}{w_scale}级（{w_label} {r.wind_kmh:.0f} km/h）{gust_s}"]
        if r.pressure_hpa > 0:
            atmo_detail.append(f"气压 {r.pressure_hpa:.0f} hPa")
        if r.visibility_km > 0:
            atmo_detail.append(f"能见度 {r.visibility_km:.1f} km")
        if r.dew_point_c is not None:
            atmo_detail.append(f"露点 {r.dew_point_c:.1f}°C")
        lines.append("• 🧭 " + " · ".join(atmo_detail))

    lines.append(f"<i>数据源：{src_lbl} · 更新 {now_s}</i>")
    return "\n".join(lines)
