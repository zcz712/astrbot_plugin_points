"""签到卡片渲染（``checkin_card``）。

只负责画图：随机底图 + 磨砂白圆角卡片 + 可配置文案，输出 JPEG 字节。
不导入 astrbot，可以脱离 AstrBot 单独测试；AstrBot 宿主自带 Pillow
（``pillow>=11.2.1``），本插件直接使用，无需额外安装绘图依赖。

字体不内置：优先使用配置指定的字体文件，否则在常见系统字体里找一个
能画出汉字的（微软雅黑 / Noto Sans CJK / 黑体 / 苹方等）；一个都找不到
时抛 :class:`CardRenderError`，由调用方回退为文字回复。
"""

from __future__ import annotations

import hashlib
import io
import math
import random
import threading
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date as date_cls
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

# 尺寸与布局常量（竖屏 1000x1414，参照参考图排版）
CARD_WIDTH = 1000
CARD_HEIGHT = 1414
CARD_RADIUS = 44
CARD_MARGIN = 50  # 卡片到画布左右边的距离
CARD_BLUR_RADIUS = 16
CARD_BRIGHTEN = 0.78  # 磨砂层与纯白的混合比例，越大越亮
JPEG_QUALITY = 90

# 登机牌排版（1380x580 横版票面，信息面板固定在右侧）
BP_WIDTH = 1380
BP_HEIGHT = 580
BP_PANEL_RADIUS = 18
BP_MAIN_BOX = (530, 36, 1140, 460)
BP_STUB_BOX = (1150, 36, 1352, 544)
BP_PERF_X = 1145
# 竖向裁切锚定：把底图 35% 高度处（人物上部）对齐到票面 y=127，
# 人物脸不被面板压住、脚部尽量保留；超宽图的横向裁切取细节最密窗口。
BP_SUBJECT_TOP_REL = 0.35
BP_SUBJECT_TOP_Y = 127

COLOR_NAVY = (22, 55, 95)          # 登机牌票面深字色
COLOR_GREEN_TEXT = (58, 152, 114)  # 登机牌绿色字 / 描边
COLOR_PERF = (150, 180, 205)       # 撕口虚线 / 分隔线
SEAT_LETTERS = "ABCDEF"            # 仿真实机型的 6 列座位

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")

# 洛天依配色：天依蓝 #66CCFF、天依绿 #66CC99，灰发色做次要文字
COLOR_BLUE = (102, 204, 255)
COLOR_BLUE_DEEP = (74, 163, 214)
COLOR_GREEN_DEEP = (74, 168, 134)
COLOR_TEXT = (47, 60, 74)
COLOR_SUB = (128, 144, 160)
COLOR_TITLE = (96, 170, 216)
COLOR_GOLD = (255, 197, 90)

WEEKDAY_NAMES = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

DEFAULT_TEXT = {
    "title": "CHECK IN WITH TIANYI",
    "streak_unit": "天",
    "streak_label": "连续打卡",
    "total_label": "累计签到",
    "points_label": "总积分",
    "awarded_label": "今日获得",
    "status_text": "今日已打卡",
    "status_hint": "明天再来",
    "slogan": "来和天依一起签到吧~",
    "reserved_note": "其中冻结 {reserved}（可用 {available}）",
    "fallback_name": "你",
    # 登机牌排版文案
    "airline_cn": "天依航空",
    "airline_en": "TIAN YI AIRWAYS",
    "flight_no": "TY712",
    "route_from": "过去",
    "route_to": "未来",
    "passenger_label": "乘客 PASSENGER",
    "seat_label": "座位 SEAT",
    "miles_label": "里程 MILES",
    "bonus_text": "+{awarded} 积分",
    "fine_print": "本票仅限当日签到使用 · 明日请重新签到",
    "stub_title": "存根 STUB",
}
TEXT_KEYS = tuple(DEFAULT_TEXT)


class CardRenderError(RuntimeError):
    """签到卡片渲染失败（例如找不到可用的中文字体）。"""


def format_date(value: date_cls) -> str:
    """把日期格式化成卡片上的 ``2026.12.10`` 形式。"""
    return f"{value.year:04d}.{value.month:02d}.{value.day:02d}"


def format_weekday(value: date_cls) -> str:
    """返回 ``星期四`` 这类星期名。"""
    return WEEKDAY_NAMES[value.weekday()]


def format_text(template: str, values: dict[str, Any]) -> str:
    """替换 ``{key}`` 占位符；不认识的占位符原样保留。"""
    result = template
    for key, value in values.items():
        result = result.replace("{" + key + "}", str(value))
    return result


def seat_for(name: str, streak: int) -> str:
    """登机牌座位号：连续天数 + 昵称哈希字母（A-F，每人固定）。

    字母取 ``MD5(昵称) mod 6``；同一昵称恒得同一字母，改昵称会换座位。
    """
    source = (name or "").strip() or "-"
    digest = hashlib.md5(source.encode("utf-8")).hexdigest()
    return f"{streak}{SEAT_LETTERS[int(digest, 16) % len(SEAT_LETTERS)]}"


@dataclass(frozen=True)
class CardData:
    """渲染一张签到卡片需要的全部动态数据。"""

    name: str
    """用户昵称（渲染前还会做清洗与截断）。"""

    date_text: str
    """日期文本，例如 ``2026.12.10``。"""

    weekday_text: str
    """星期文本，例如 ``星期四``。"""

    streak: int
    """连续签到天数（卡片主视觉）。"""

    total: int
    """累计签到次数。"""

    points: int
    """当前总积分。"""

    awarded: int
    """本次签到获得的积分。"""

    reserved: int = 0
    """冻结积分（大于 0 时在卡片上显示提示行）。"""

    available: int = 0
    """可用积分（配合冻结提示行显示）。"""

    def placeholders(self) -> dict[str, Any]:
        """供自定义文案使用的占位符字典。"""
        return {
            "name": self.name,
            "date": self.date_text,
            "weekday": self.weekday_text,
            "days": self.streak,
            "total": self.total,
            "points": self.points,
            "awarded": self.awarded,
            "reserved": self.reserved,
            "available": self.available,
        }


@dataclass
class CardSettings:
    """签到卡片的配置（分组 ``checkin_card`` 的解析结果）。"""

    data_dir: Path
    """插件数据目录，上传的背景图相对路径以它为基准。"""

    enabled: bool = True
    layout: str = "side"
    """``side`` 侧边磨砂卡片；``boarding`` 登机牌横版票面。"""

    card_side: str = "auto"
    """``auto`` 每张底图自动避让人物；``left`` / ``right`` 固定卡片位置。

    仅侧边卡片排版生效。
    """

    mirror_character: bool = True
    """登机牌排版：人物在右的底图是否水平镜像到左侧。"""

    backgrounds: tuple[Path, ...] = ()
    """侧边卡片排版上传的底图（``files/...`` 相对路径）。"""

    background_dir: Path | None = None
    """侧边卡片额外的底图目录；``None`` 用默认的 ``data_dir/checkin_card``。"""

    boarding_backgrounds: tuple[Path, ...] = ()
    """登机牌排版上传的底图（``files/...`` 相对路径），与侧边图池互不相通。"""

    boarding_background_dir: Path | None = None
    """登机牌额外的底图目录；``None`` 用默认的 ``data_dir/checkin_card_boarding``。"""

    font_path: str = ""
    text: dict[str, str] = field(default_factory=dict)

    def text_value(self, key: str) -> str:
        """取一条文案；留空或缺失时用默认值。"""
        value = str(self.text.get(key, "")).strip()
        return value or DEFAULT_TEXT[key]

    def text_template(self, key: str) -> str | None:
        """同 :meth:`text_value`，但配置里**显式留空**返回空串。

        供「留空表示不显示」的文案（如冻结提示行）使用；键缺失时
        仍返回默认值。
        """
        if key not in self.text:
            return DEFAULT_TEXT[key]
        return str(self.text[key]).strip()

    @classmethod
    def from_config(cls, config: Any, data_dir: Path) -> CardSettings:
        """从插件配置解析卡片设置；缺项补默认值，坏值不抛错。"""
        group = config.get("checkin_card") if isinstance(config, dict) else None
        if not isinstance(group, dict):
            group = {}

        enabled = _as_bool(group.get("enabled"), True)
        layout = str(group.get("layout") or "").strip().lower()
        if layout not in ("side", "boarding"):
            layout = "side"
        side = str(group.get("card_side") or "").strip().lower()
        if side not in ("auto", "left", "right"):
            side = "auto"

        uploads: list[Path] = []
        raw_uploads = group.get("backgrounds")
        if isinstance(raw_uploads, (list, tuple)):
            for item in raw_uploads:
                resolved = _safe_join(data_dir, str(item))
                if resolved is not None:
                    uploads.append(resolved)

        raw_dir = str(group.get("background_dir") or "").strip()
        if raw_dir:
            directory = Path(raw_dir)
            if not directory.is_absolute():
                directory = data_dir / directory
        else:
            directory = data_dir / "checkin_card"

        boarding_uploads: list[Path] = []
        raw_boarding_uploads = group.get("boarding_backgrounds")
        if isinstance(raw_boarding_uploads, (list, tuple)):
            for item in raw_boarding_uploads:
                resolved = _safe_join(data_dir, str(item))
                if resolved is not None:
                    boarding_uploads.append(resolved)

        raw_boarding_dir = str(group.get("boarding_background_dir") or "").strip()
        if raw_boarding_dir:
            boarding_directory = Path(raw_boarding_dir)
            if not boarding_directory.is_absolute():
                boarding_directory = data_dir / boarding_directory
        else:
            boarding_directory = data_dir / "checkin_card_boarding"

        text: dict[str, str] = {}
        raw_text = group.get("text")
        if isinstance(raw_text, dict):
            for key, value in raw_text.items():
                if key in TEXT_KEYS:
                    text[str(key)] = str(value)

        return cls(
            data_dir=data_dir,
            enabled=enabled,
            layout=layout,
            card_side=side,
            mirror_character=_as_bool(group.get("mirror_character"), True),
            backgrounds=tuple(uploads),
            background_dir=directory,
            boarding_backgrounds=tuple(boarding_uploads),
            boarding_background_dir=boarding_directory,
            font_path=str(group.get("font_path") or "").strip(),
            text=text,
        )


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _safe_join(base: Path, rel: str) -> Path | None:
    """把配置里的 ``files/...`` 相对路径解析成数据目录内的绝对路径。"""
    text = rel.replace("\\", "/").strip().lstrip("/")
    if not text:
        return None
    candidate = (base / text).resolve()
    try:
        candidate.relative_to(base.resolve())
    except ValueError:
        return None
    return candidate


def list_backgrounds(settings: CardSettings) -> list[Path]:
    """侧边卡片图池：合并「上传列表 + 目录扫描」；去重并过滤不存在的。"""
    seen: set[str] = set()
    paths: list[Path] = []
    for candidate in (
        *settings.backgrounds,
        *sorted(_dir_images(settings.background_dir)),
    ):
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            paths.append(candidate)
    return paths


def list_boarding_backgrounds(settings: CardSettings) -> list[Path]:
    """登机牌图池：与侧边卡片图池互不相通，规则同 :func:`list_backgrounds`。"""
    seen: set[str] = set()
    paths: list[Path] = []
    for candidate in (
        *settings.boarding_backgrounds,
        *sorted(_dir_images(settings.boarding_background_dir)),
    ):
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            paths.append(candidate)
    return paths


def _dir_images(directory: Path | None) -> list[Path]:
    """扫描一个底图目录里的图片文件（按文件名排序）。"""
    if directory is None or not directory.is_dir():
        return []
    found = [
        item
        for item in directory.iterdir()
        if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES
    ]
    return sorted(found, key=lambda p: p.name)


# ----------------------------------------------------------------------
# 底图
# ----------------------------------------------------------------------
_background_cache: OrderedDict[tuple[str, int], Image.Image] = OrderedDict()
_background_lock = threading.Lock()
_BACKGROUND_CACHE_MAX = 8


def clear_background_cache() -> None:
    """清空底图缓存（测试用；运行期无需调用）。"""
    with _background_lock:
        _background_cache.clear()


def _fit_background(
    image: Image.Image,
    side_hint: str | None = None,
) -> tuple[Image.Image, str]:
    """EXIF 补正、压平透明通道，等比放大铺满画布后裁切（顶部对齐）。

    比画布宽的图裁竖条时选细节最密集的位置（尽量对准人物，避免把人
    裁掉）；同时比较左右两半的细节密度，返回 ``(底图, 卡片应放的一侧)``，
    ``side_hint``（文件名前缀）非空时跳过检测直接采用。
    """
    image = ImageOps.exif_transpose(image)
    if image.mode == "RGBA":
        flat = Image.new("RGB", image.size, (238, 247, 255))
        flat.paste(image, mask=image.split()[3])
    else:
        flat = image.convert("RGB")
    width, height = flat.size
    scale = max(CARD_WIDTH / width, CARD_HEIGHT / height)
    scaled = flat.resize(
        (
            max(CARD_WIDTH, int(width * scale + 0.5)),
            max(CARD_HEIGHT, int(height * scale + 0.5)),
        ),
        Image.Resampling.BICUBIC,
    )
    x0 = _pick_crop_x(scaled)
    fitted = scaled.crop((x0, 0, x0 + CARD_WIDTH, CARD_HEIGHT))
    side = side_hint or _detect_side(fitted)
    return fitted, side


def _detect_side(fitted: Image.Image) -> str:
    """返回卡片应放的一侧：左右两半里「强边缘」较少（较空）的那边。

    对边缘能量取平方再求和：人物轮廓是高对比的强边缘，楼宇窗户这类
    密集弱纹理会被压低权重（实测比直接求和可靠）。两边差距不足总数
    1% 时视为真正均衡，默认放右侧（与参考图一致）。
    """
    mini = fitted.convert("L").resize((60, 84), Image.Resampling.BILINEAR)
    mini = mini.filter(ImageFilter.FIND_EDGES)
    data = mini.tobytes()
    left = right = 0
    for y in range(84):
        row = y * 60
        for x in range(30):
            value = data[row + x]
            left += value * value
        for x in range(30, 60):
            value = data[row + x]
            right += value * value
    total = left + right
    if total == 0 or abs(left - right) * 100 < total:
        return "right"
    return "right" if left > right else "left"


def _side_hint(path: Path) -> str | None:
    """文件名前缀手动指定卡片位置：``L-`` / ``左-`` 左，``R-`` / ``右-`` 右。"""
    name = path.name.strip().lower()
    for prefix, side in _SIDE_PREFIXES.items():
        if name.startswith(prefix):
            return side
    return None


_SIDE_PREFIXES = {
    "l-": "left",
    "左-": "left",
    "r-": "right",
    "右-": "right",
}


def _pick_crop_x(scaled: Image.Image, target_width: int = CARD_WIDTH) -> int:
    """宽图裁竖条时，选边缘能量最高的窗口（人物位置）。"""
    overflow = scaled.width - target_width
    if overflow <= 0:
        return 0
    mini_w = 100
    mini_h = max(1, scaled.height * mini_w // scaled.width)
    mini = scaled.convert("L").resize((mini_w, mini_h), Image.Resampling.BILINEAR)
    mini = mini.filter(ImageFilter.FIND_EDGES)
    data = mini.tobytes()
    col_sums = [
        sum(data[y * mini_w + x] for y in range(mini_h)) for x in range(mini_w)
    ]
    window = max(1, target_width * mini_w // scaled.width)
    best_x, best_sum = 0, -1
    for start in range(mini_w - window + 1):
        total = sum(col_sums[start : start + window])
        if total > best_sum:
            best_sum, best_x = total, start
    span = max(1, mini_w - window)
    return min(overflow, best_x * overflow // span)


def _load_fitted(path: Path) -> tuple[Image.Image, str] | None:
    """读取一张底图并裁切到画布尺寸；带 LRU 缓存，失败返回 ``None``。

    返回 ``(底图, 卡片应放的一侧)``。
    """
    try:
        mtime = int(path.stat().st_mtime)
    except OSError:
        return None
    key = (str(path), mtime)
    with _background_lock:
        hit = _background_cache.get(key)
        if hit is not None:
            _background_cache.move_to_end(key)
            return hit[0].copy(), hit[1]
    try:
        with Image.open(path) as opened:
            fitted, side = _fit_background(opened, _side_hint(path))
    except Exception:
        return None
    with _background_lock:
        _background_cache[key] = (fitted, side)
        while len(_background_cache) > _BACKGROUND_CACHE_MAX:
            _background_cache.popitem(last=False)
    return fitted.copy(), side


def fallback_background() -> Image.Image:
    """图池为空或全部损坏时的内置底图：天依蓝渐变 + 柔光圆点。"""
    top = (142, 216, 255)
    bottom = (235, 249, 255)
    image = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT))
    draw = ImageDraw.Draw(image)
    for y in range(CARD_HEIGHT):
        ratio = y / (CARD_HEIGHT - 1)
        color = tuple(
            int(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3)
        )
        draw.line([(0, y), (CARD_WIDTH, y)], fill=color)

    glow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    spots = (
        (170, 240, 150, 26),
        (760, 180, 90, 20),
        (820, 620, 170, 18),
        (140, 820, 120, 16),
        (620, 1120, 200, 14),
        (260, 1290, 110, 12),
    )
    for cx, cy, radius, alpha in spots:
        glow_draw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            fill=(255, 255, 255, alpha * 5),
        )
    glow = glow.filter(ImageFilter.GaussianBlur(48))
    image.paste(glow, (0, 0), glow)
    return image


def pick_background(
    settings: CardSettings, rng: random.Random
) -> tuple[Image.Image, str]:
    """从图池随机抽一张；逐张重试，全部失败用内置渐变底。

    返回 ``(底图, 卡片应放的一侧)``。
    """
    pool = list(list_backgrounds(settings))
    if pool:
        rng.shuffle(pool)
        for path in pool:
            loaded = _load_fitted(path)
            if loaded is not None:
                return loaded
    return fallback_background(), "right"


# ----------------------------------------------------------------------
# 登机牌底图
# ----------------------------------------------------------------------
_boarding_cache: OrderedDict[tuple[str, int, bool], Image.Image] = OrderedDict()


def clear_boarding_cache() -> None:
    """清空登机牌底图缓存（测试用；运行期无需调用）。"""
    with _background_lock:
        _boarding_cache.clear()


def _fit_boarding(
    image: Image.Image,
    side_hint: str | None = None,
    mirror: bool = True,
) -> tuple[Image.Image, bool]:
    """登机牌底图：EXIF 补正、压平透明通道，等比铺满 1380x580 后锚定裁切。

    竖向把底图 35% 高度处（人物上部）对齐到票面 ``BP_SUBJECT_TOP_Y``，
    人物脸不被右侧面板压住、脚部尽量保留；超宽图的横向裁切选细节最
    密集窗口。信息面板固定在右侧：检测人物在右（空侧在左）且允许
    镜像时水平翻转底图让人物落到左侧；``side_hint`` 为 ``left`` /
    ``right`` 时直接当作人物位置、跳过检测。返回 ``(底图, 是否镜像)``。
    """
    image = ImageOps.exif_transpose(image)
    if image.mode == "RGBA":
        flat = Image.new("RGB", image.size, (238, 247, 255))
        flat.paste(image, mask=image.split()[3])
    else:
        flat = image.convert("RGB")
    width, height = flat.size
    scale = max(BP_WIDTH / width, BP_HEIGHT / height)
    scaled = flat.resize(
        (
            max(BP_WIDTH, int(width * scale + 0.5)),
            max(BP_HEIGHT, int(height * scale + 0.5)),
        ),
        Image.Resampling.BICUBIC,
    )
    if side_hint == "left":
        flipped = False
    elif side_hint == "right":
        flipped = True
    else:
        # _detect_side 返回「较空的一侧」；空侧在左说明人物在右
        flipped = mirror and _detect_side(scaled) == "left"
    if flipped:
        scaled = scaled.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    y0 = int(BP_SUBJECT_TOP_REL * scaled.height) - BP_SUBJECT_TOP_Y
    y0 = max(0, min(y0, scaled.height - BP_HEIGHT))
    x0 = _pick_crop_x(scaled, BP_WIDTH)
    fitted = scaled.crop((x0, y0, x0 + BP_WIDTH, y0 + BP_HEIGHT))
    return fitted, flipped


def _load_boarding(path: Path, mirror: bool) -> Image.Image | None:
    """读取一张登机牌底图（含裁切与镜像），带 LRU 缓存；失败返回 ``None``。"""
    try:
        mtime = int(path.stat().st_mtime)
    except OSError:
        return None
    key = (str(path), mtime, mirror)
    with _background_lock:
        hit = _boarding_cache.get(key)
        if hit is not None:
            _boarding_cache.move_to_end(key)
            return hit.copy()
    try:
        with Image.open(path) as opened:
            fitted, _flipped = _fit_boarding(opened, _side_hint(path), mirror)
    except Exception:
        return None
    with _background_lock:
        _boarding_cache[key] = fitted
        while len(_boarding_cache) > _BACKGROUND_CACHE_MAX:
            _boarding_cache.popitem(last=False)
    return fitted.copy()


def _fallback_boarding() -> Image.Image:
    """图池为空或全部损坏时登机牌的内置底图：天依蓝渐变 + 柔光圆点。"""
    top = (142, 216, 255)
    bottom = (235, 249, 255)
    image = Image.new("RGB", (BP_WIDTH, BP_HEIGHT))
    draw = ImageDraw.Draw(image)
    for y in range(BP_HEIGHT):
        ratio = y / (BP_HEIGHT - 1)
        color = tuple(
            int(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3)
        )
        draw.line([(0, y), (BP_WIDTH, y)], fill=color)
    # 用 L 蒙版 + 纯白叠加做柔光：避免 RGBA 逐通道模糊在光斑边缘产生暗色 fringe
    mask = Image.new("L", image.size, 0)
    mask_draw = ImageDraw.Draw(mask)
    spots = (
        (180, 120, 130, 24),
        (1080, 90, 100, 20),
        (980, 380, 170, 16),
        (420, 460, 140, 14),
        (1240, 300, 110, 12),
    )
    for cx, cy, radius, alpha in spots:
        mask_draw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            fill=alpha * 5,
        )
    mask = mask.filter(ImageFilter.GaussianBlur(42))
    white = Image.new("RGB", image.size, (255, 255, 255))
    image.paste(white, (0, 0), mask)
    return image


def _pick_boarding_background(
    settings: CardSettings, rng: random.Random
) -> Image.Image:
    """从登机牌图池随机抽一张；逐张重试，全部失败用内置渐变底。"""
    pool = list(list_boarding_backgrounds(settings))
    if pool:
        rng.shuffle(pool)
        for path in pool:
            loaded = _load_boarding(path, settings.mirror_character)
            if loaded is not None:
                return loaded
    return _fallback_boarding()


# ----------------------------------------------------------------------
# 字体
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class _FontFile:
    path: str
    index: int = 0
    bold: bool = False


# 依次尝试的系统中文字体；bold 标记该文件是否适合做粗体
_FONT_CANDIDATES = (
    _FontFile("C:/Windows/Fonts/msyhbd.ttc", 0, True),
    _FontFile("C:/Windows/Fonts/msyh.ttc"),
    _FontFile("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2, True),
    _FontFile("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    _FontFile("C:/Windows/Fonts/NotoSansSC-VF.ttf"),
    _FontFile("C:/Windows/Fonts/simhei.ttf", 0, True),
    _FontFile("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    _FontFile("C:/Windows/Fonts/Dengb.ttf", 0, True),
    _FontFile("C:/Windows/Fonts/Deng.ttf"),
    _FontFile("/System/Library/Fonts/PingFang.ttc"),
    _FontFile("C:/Windows/Fonts/MiSans-Regular.otf"),
)

_PROBE_CHAR = "签"
# Unicode 未分配码位：字体缺字形时画出来的是同一个「方框」，
# 两个字符的渲染结果相同即说明该字体画不出汉字。
_UNASSIGNED_CHAR = "\u0378"
_PROBE_CANVAS = 96


def _render_pattern(font: ImageFont.FreeTypeFont, char: str) -> bytes:
    image = Image.new("L", (_PROBE_CANVAS, _PROBE_CANVAS), 0)
    draw = ImageDraw.Draw(image)
    draw.text((_PROBE_CANVAS // 2, _PROBE_CANVAS // 2), char, font=font, fill=255)
    return image.tobytes()


def _font_file_ok(spec: _FontFile) -> bool:
    """文件能加载且真的画得出汉字（排除纯英文字体）。"""
    try:
        font = ImageFont.truetype(spec.path, 48, index=spec.index)
        probe = _render_pattern(font, _PROBE_CHAR)
    except Exception:
        return False
    try:
        missing = _render_pattern(font, _UNASSIGNED_CHAR)
    except Exception:  # pragma: no cover - 极少数字体连缺字形都画不了
        return probe.count(255) > 8
    return probe != missing


class FontSet:
    """一对（粗体/常规）字体文件，按字号缓存实例。"""

    def __init__(
        self,
        bold_spec: _FontFile,
        regular_spec: _FontFile,
        label: str,
    ) -> None:
        self._bold_spec = bold_spec
        self._regular_spec = regular_spec
        self.label = label
        self._cache: dict[tuple[str, int, int], ImageFont.FreeTypeFont] = {}
        self._lock = threading.Lock()

    def font(self, size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
        spec = self._bold_spec if bold else self._regular_spec
        key = (spec.path, spec.index, size)
        with self._lock:
            font = self._cache.get(key)
            if font is None:
                font = ImageFont.truetype(spec.path, size, index=spec.index)
                self._cache[key] = font
            return font


_fontset_cache: dict[str, FontSet] = {}
_fontset_lock = threading.Lock()


def find_fonts(font_path: str = "") -> FontSet:
    """解析字体：配置了 ``font_path`` 就只用它，否则按候选表找系统字体。

    找不到能画出汉字的字体时抛 :class:`CardRenderError`。
    """
    key = font_path.strip()
    with _fontset_lock:
        cached = _fontset_cache.get(key)
    if cached is not None:
        return cached

    fontset = _resolve_fontset(key)
    with _fontset_lock:
        _fontset_cache[key] = fontset
    return fontset


def _resolve_fontset(font_path: str) -> FontSet:
    if font_path:
        spec = _FontFile(font_path)
        if _font_file_ok(spec):
            return FontSet(spec, spec, Path(font_path).name)
        raise CardRenderError(f"配置的字体文件无法使用或画不出汉字：{font_path}")

    bold: _FontFile | None = None
    regular: _FontFile | None = None
    for spec in _FONT_CANDIDATES:
        if not _font_file_ok(spec):
            continue
        if spec.bold and bold is None:
            bold = spec
        if not spec.bold and regular is None:
            regular = spec
        if bold is not None and regular is not None:
            break
    if bold is None and regular is None:
        raise CardRenderError(
            "没有找到能画出中文的系统字体；"
            "请在插件配置「签到卡片」里填写 font_path 指向一个中文"
            "字体文件（如 msyh.ttc）。"
        )
    if bold is None:
        bold = regular
    if regular is None:
        regular = bold
    return FontSet(bold, regular, str(bold.path))


# ----------------------------------------------------------------------
# 文本工具
# ----------------------------------------------------------------------
def _visible(font: ImageFont.FreeTypeFont, char: str) -> bool:
    """该字体是否真的能画出这个字符（画不出 emoji / 生僻字时剔除）。"""
    try:
        probe = _render_pattern(font, char)
        missing = _render_pattern(font, _UNASSIGNED_CHAR)
    except Exception:  # pragma: no cover
        return False
    return probe != missing


def sanitize_name(
    raw: str,
    fontset: FontSet,
    fallback: str,
    max_width: int,
    font_size: int = 46,
) -> str:
    """清洗昵称：去控制字符与字体画不出的字符，超宽截断加省略号。

    ``font_size`` 是截断度量用的字号，调用方按实际渲染字号传入，
    避免按更大字号度量导致过早截断；默认 46 保持旧调用行为。
    """
    font = fontset.font(font_size, bold=True)
    measure = ImageDraw.Draw(Image.new("L", (8, 8)))
    cleaned: list[str] = []
    for char in (raw or "").strip():
        if unicodedata.category(char).startswith("C"):
            cleaned.append(" " if char.isspace() else "")
            continue
        cleaned.append(char if _visible(font, char) else "")
    text = "".join(cleaned)
    text = " ".join(text.split())
    if not text:
        return fallback

    ellipsis = "…"
    if not _visible(font, ellipsis):
        ellipsis = ""
    width = 0.0
    for index, char in enumerate(text):
        width += measure.textlength(char, font=font)
        if width > max_width:
            keep = text[:index]
            if ellipsis:
                while keep:
                    tail = keep + ellipsis
                    if measure.textlength(tail, font=font) <= max_width:
                        return tail
                    keep = keep[:-1]
            return keep
    return text


def _ink_top_delta(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
) -> float:
    """量「顶部锚定」时墨迹顶与锚定点的距离（字体 ascent 相关）。"""
    bbox = draw.textbbox(xy, text, font=font, anchor="la")
    return bbox[1] - xy[1]


def _draw_ink_top(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill,
) -> None:
    """把文字**墨迹顶**钉在 ``xy`` 处绘制。

    不同字体的 ascent / cap height 差异很大（微软雅黑与等线在 150px
    字号下墨迹位置可差 30px），按锚定点定位会让排版随字体漂移；
    先用 ``textbbox`` 量出偏移再回补，保证任何字体墨迹都落在设计位置。
    """
    delta = _ink_top_delta(draw, xy, text, font)
    draw.text((xy[0], xy[1] - delta), text, font=font, fill=fill)


def _draw_tracked(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill,
    tracking: int,
    stroke_width: int = 0,
    stroke_fill=(255, 255, 255),
) -> None:
    """带字距地画一行字（标题用），墨迹顶钉在 ``xy`` 处。

    ``stroke_width`` 非零时带描边（登机牌画在底图上的标题用）。
    """
    if not text:
        return
    delta = _ink_top_delta(draw, xy, text, font)
    kwargs: dict[str, Any] = {}
    if stroke_width:
        kwargs = {"stroke_width": stroke_width, "stroke_fill": stroke_fill}
    x, y = xy
    for char in text:
        draw.text((x, y - delta), char, font=font, fill=fill, **kwargs)
        x += draw.textlength(char, font=font) + tracking


def _shrink_font(
    fontset: FontSet,
    text: str,
    size: int,
    max_width: float,
    measure: ImageDraw.ImageDraw,
    minimum: int = 24,
) -> ImageFont.FreeTypeFont:
    """从 ``size`` 起按 2 递减字号，直到文本宽度放得下。"""
    while size > minimum:
        font = fontset.font(size, bold=True)
        if measure.textlength(text, font=font) <= max_width:
            return font
        size -= 2
    return fontset.font(minimum, bold=True)


# ----------------------------------------------------------------------
# 卡片合成
# ----------------------------------------------------------------------
def _draw_note_icon(overlay: Image.Image, cx: int, cy: int, radius: int) -> None:
    """画蓝色圆形音符图标（多边形绘制，不依赖字体）。"""
    icon = Image.new("RGBA", overlay.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(icon)
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius), fill=COLOR_BLUE
    )
    white = (255, 255, 255, 255)
    stem_w = max(3, radius // 7)
    head_w = radius * 0.62
    head_h = head_w * 0.72
    # 单个八分音符：符头 + 符杆 + 小旗
    head_cx, head_cy = cx - radius * 0.22, cy + radius * 0.4
    draw.ellipse(
        (
            head_cx - head_w,
            head_cy - head_h,
            head_cx + head_w,
            head_cy + head_h,
        ),
        fill=white,
    )
    stem_top = cy - radius * 0.55
    stem_bottom = head_cy - head_h * 0.2
    stem_x = head_cx + head_w - stem_w
    draw.rectangle(
        (stem_x, stem_top, stem_x + stem_w, stem_bottom), fill=white
    )
    flag = [
        (stem_x + stem_w, stem_top),
        (stem_x + stem_w + radius * 0.42, stem_top + radius * 0.3),
        (stem_x + stem_w, stem_top + radius * 0.52),
    ]
    draw.polygon(flag, fill=white)
    overlay.alpha_composite(icon)


def _draw_sparkle(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, radius: float, fill
) -> None:
    """画一颗四角小星星（昵称后的装饰，替代 emoji）。"""
    arm = radius * 0.24
    draw.polygon(
        [
            (cx, cy - radius),
            (cx + arm, cy - arm),
            (cx + radius, cy),
            (cx + arm, cy + arm),
            (cx, cy + radius),
            (cx - arm, cy + arm),
            (cx - radius, cy),
            (cx - arm, cy - arm),
        ],
        fill=fill,
    )


def _frosted_layer(base: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    """磨砂白卡片：裁出底图区域 → 高斯模糊 → 与白色混合。"""
    region = base.crop(box)
    blurred = region.filter(ImageFilter.GaussianBlur(CARD_BLUR_RADIUS))
    white = Image.new("RGB", blurred.size, (255, 255, 255))
    return Image.blend(blurred, white, CARD_BRIGHTEN)


def _paste_number_gradient(
    overlay: Image.Image,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    anchor: str = "ls",
) -> None:
    """把大数字用蓝色渐变填充画到卡片上（默认基线锚定）。"""
    mask = Image.new("L", overlay.size, 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.text(xy, text, font=font, fill=255, anchor=anchor)
    bbox = mask.getbbox()
    if bbox is None:
        return
    gradient = Image.new(
        "RGBA", overlay.size, COLOR_BLUE + (255,)
    )
    top = COLOR_BLUE
    bottom = COLOR_BLUE_DEEP
    grad_draw = ImageDraw.Draw(gradient)
    y0, y1 = bbox[1], bbox[3]
    for y in range(y0, y1 + 1):
        ratio = (y - y0) / max(1, y1 - y0)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3))
        grad_draw.line([(bbox[0], y), (bbox[2] + 1, y)], fill=color + (255,))
    overlay.paste(gradient, (0, 0), mask)


def _render_content(
    card: Image.Image,
    data: CardData,
    settings: CardSettings,
    fontset: FontSet,
) -> Image.Image:
    """在磨砂卡片上绘制全部内容，返回内容层（RGBA）。"""
    card_w, card_h = card.size
    pad = 42
    inner_w = card_w - pad * 2
    measure = ImageDraw.Draw(Image.new("L", (8, 8)))
    values = data.placeholders()

    overlay = Image.new("RGBA", card.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # ---- 标题行：音符图标 + 标题 + 日期 ----
    # 文字块（标题+日期）与蓝色圆点垂直居中：圆心 pad+22，
    # 标题墨顶 = 圆心-24、日期墨顶 = 圆心+2，文字块与圆上下齐平。
    icon_cy = pad + 22
    _draw_note_icon(overlay, pad + 22, icon_cy, 22)
    title = settings.text_value("title")
    title_font = fontset.font(21, bold=True)
    _draw_tracked(
        draw,
        (pad + 62, icon_cy - 24),
        title,
        title_font,
        COLOR_TITLE + (255,),
        3,
    )
    date_text = f"{data.date_text} • {data.weekday_text}"
    _draw_ink_top(
        draw,
        (pad + 62, icon_cy + 2),
        date_text,
        fontset.font(22),
        COLOR_SUB + (255,),
    )

    # ---- 昵称 + 小星星 ----
    name_y = pad + 108
    name = sanitize_name(
        data.name, fontset, settings.text_value("fallback_name"), inner_w - 46
    )
    name_font = fontset.font(46, bold=True)
    _draw_ink_top(draw, (pad, name_y), name, name_font, COLOR_TEXT + (255,))
    name_w = measure.textlength(name, font=name_font)
    _draw_sparkle(
        draw, pad + name_w + 22, name_y + 26, 12, COLOR_GOLD + (255,)
    )

    # ---- 连续天数主视觉 ----
    number = str(data.streak)
    unit = settings.text_value("streak_unit")
    num_size = 150
    # 数字墨高按字体 cap height 归一：不同字体同样字号的数字高度
    # 可差 30px（雅黑 115 / 等线 103 / 黑体 105），先放大到统一墨高
    probe = fontset.font(num_size, bold=True)
    probe_box = measure.textbbox((0, 0), "0", font=probe)
    probe_h = probe_box[3] - probe_box[1]
    if probe_h > 0:
        num_size = max(60, round(num_size * 150 / probe_h))
    while num_size > 90:
        num_font = fontset.font(num_size, bold=True)
        if (
            measure.textlength(number, font=num_font)
            + measure.textlength(unit, font=fontset.font(40, bold=True))
            + 16
            <= inner_w
        ):
            break
        num_size -= 10
    num_font = fontset.font(num_size, bold=True)
    num_x = pad
    # 数字基线是固定布局锚点：cap 归一后数字墨迹恒在 [基线-150, 基线]，
    # 后续标签与统计行的位置不随字体漂移。
    num_baseline = name_y + 62 + 150
    # 光晕（画在内容层下面，稍后合成）；数字与单位统一基线锚定
    glow = Image.new("RGBA", card.size, (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.text(
        (num_x, num_baseline),
        number,
        font=num_font,
        fill=COLOR_BLUE + (115,),
        anchor="ls",
    )
    glow = glow.filter(ImageFilter.GaussianBlur(14))
    overlay = Image.alpha_composite(glow, overlay)
    draw = ImageDraw.Draw(overlay)
    _paste_number_gradient(overlay, (num_x, num_baseline), number, num_font)
    unit_x = num_x + measure.textlength(number, font=num_font) + 12
    # 单位与数字共用基线（anchor="ls"）。若按顶部对齐，汉字墨迹会伸到
    # 数字基线以下 20+ 像素，数字较窄（一位数）时正好压住「连续打卡」标签行。
    draw.text(
        (unit_x, num_baseline),
        unit,
        font=fontset.font(40, bold=True),
        fill=COLOR_BLUE_DEEP + (255,),
        anchor="ls",
    )
    _draw_ink_top(
        draw,
        (num_x, num_baseline + 14),
        settings.text_value("streak_label"),
        fontset.font(24),
        COLOR_SUB + (255,),
    )

    # ---- 三列统计 ----
    stats_y = num_baseline + 62
    stat_label_font = fontset.font(21)
    columns = (
        (str(data.total), settings.text_value("total_label")),
        (str(data.points), settings.text_value("points_label")),
        (f"+{data.awarded}", settings.text_value("awarded_label")),
    )
    col_w = inner_w / 3
    for index, (value, label) in enumerate(columns):
        x = pad + int(col_w * index)
        value_font = _shrink_font(fontset, value, 40, col_w - 8, measure)
        _draw_ink_top(draw, (x, stats_y), value, value_font, COLOR_TEXT + (255,))
        _draw_ink_top(
            draw,
            (x, stats_y + 52),
            label,
            stat_label_font,
            COLOR_SUB + (255,),
        )

    # ---- 冻结提示（可选；文案留空表示不显示该行）----
    note_y = stats_y + 96
    if data.reserved > 0:
        note_template = settings.text_template("reserved_note")
        if note_template:
            note = format_text(note_template, values)
            _draw_ink_top(
                draw,
                (pad, note_y),
                note,
                fontset.font(21),
                COLOR_GREEN_DEEP + (255,),
            )

    # ---- 状态条 ----
    bar_y = card_h - 76 - 88
    bar_h = 76
    draw.rounded_rectangle(
        (pad, bar_y, pad + inner_w, bar_y + bar_h),
        radius=24,
        fill=COLOR_BLUE + (38,),
    )
    _draw_ink_top(
        draw,
        (pad + 28, bar_y + 22),
        settings.text_value("status_text"),
        fontset.font(28, bold=True),
        COLOR_TEXT + (255,),
    )
    hint = settings.text_value("status_hint")
    hint_font = fontset.font(24, bold=True)
    hint_w = measure.textlength(hint, font=hint_font)
    _draw_ink_top(
        draw,
        (pad + inner_w - 28 - hint_w, bar_y + 24),
        hint,
        hint_font,
        COLOR_BLUE_DEEP + (255,),
    )

    # ---- 底部标语 ----
    slogan = format_text(settings.text_value("slogan"), values)
    slogan_font = fontset.font(22)
    slogan_w = measure.textlength(slogan, font=slogan_font)
    _draw_ink_top(
        draw,
        (int((card_w - slogan_w) / 2), card_h - 58),
        slogan,
        slogan_font,
        COLOR_SUB + (255,),
    )
    return overlay


def _compose_card(
    base: Image.Image,
    data: CardData,
    settings: CardSettings,
    fontset: FontSet,
    side: str,
) -> Image.Image:
    """底图 + 投影 + 磨砂卡片 + 内容。"""
    card_w = CARD_WIDTH // 2
    card_h = 760
    place = settings.card_side if settings.card_side in ("left", "right") else side
    x0 = CARD_WIDTH - CARD_MARGIN - card_w
    if place == "left":
        x0 = CARD_MARGIN
    y0 = (CARD_HEIGHT - card_h) // 2
    box = (x0, y0, x0 + card_w, y0 + card_h)

    # 投影
    shadow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.rounded_rectangle(
        (x0 + 6, y0 + 14, x0 + card_w + 6, y0 + card_h + 14),
        radius=CARD_RADIUS,
        fill=(30, 50, 70, 70),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    base.paste(shadow, (0, 0), shadow)

    # 磨砂卡片本体
    frost = _frosted_layer(base, box)
    mask = Image.new("L", (card_w, card_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, card_w, card_h), radius=CARD_RADIUS, fill=255
    )
    base.paste(frost, (x0, y0), mask)

    # 白色描边（RGB 画布，不带 alpha）
    edge = ImageDraw.Draw(base)
    edge.rounded_rectangle(
        (x0, y0, x0 + card_w, y0 + card_h),
        radius=CARD_RADIUS,
        outline=(255, 255, 255),
        width=2,
    )

    overlay = _render_content(frost, data, settings, fontset)
    base.paste(overlay, (x0, y0), overlay)
    return base


# ----------------------------------------------------------------------
# 登机牌排版
# ----------------------------------------------------------------------
def _dashed_line(
    draw: ImageDraw.ImageDraw,
    start: tuple[int, int],
    end: tuple[int, int],
    dash: int,
    gap: int,
    fill,
    width: int,
) -> None:
    """虚线（撕口 / 航线）。"""
    x1, y1 = start
    x2, y2 = end
    length = math.hypot(x2 - x1, y2 - y1)
    if length <= 0:
        return
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    pos = 0.0
    while pos < length:
        stop = min(pos + dash, length)
        draw.line(
            [(x1 + ux * pos, y1 + uy * pos), (x1 + ux * stop, y1 + uy * stop)],
            fill=fill,
            width=width,
        )
        pos += dash + gap


def _draw_ink_top_stroked(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill,
    stroke: int,
    stroke_fill=(255, 255, 255),
) -> None:
    """墨迹顶钉位的描边文字（画在底图上的标题，任意背景可读）。"""
    delta = _ink_top_delta(draw, xy, text, font)
    draw.text(
        (xy[0], xy[1] - delta),
        text,
        font=font,
        fill=fill,
        stroke_width=stroke,
        stroke_fill=stroke_fill,
    )


def _draw_ink_center(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill,
) -> None:
    """把文字墨迹盒中心对齐到 (cx, cy)（药丸里的文字用）。"""
    width = draw.textlength(text, font=font)
    bbox = draw.textbbox((0, 0), text, font=font)
    draw.text(
        (cx - width / 2, cy - (bbox[1] + bbox[3]) / 2), text, font=font, fill=fill
    )


def _draw_plane_icon(
    overlay: Image.Image,
    cx: float,
    cy: float,
    size: float,
    color,
    halo=None,
) -> None:
    """纸飞机图标（航线中点），多边形绘制不依赖字体。"""
    icon = Image.new("RGBA", overlay.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(icon)
    if halo:
        radius = size * 1.15
        draw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius), fill=halo
        )
    draw.polygon(
        [
            (cx - 0.8 * size, cy - 0.38 * size),
            (cx + 0.95 * size, cy),
            (cx - 0.8 * size, cy + 0.38 * size),
            (cx - 0.45 * size, cy),
        ],
        fill=color,
    )
    overlay.alpha_composite(icon)


def _pseudo_qr(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    size: int,
    seed: int,
    fg,
    bg=None,
) -> None:
    """装饰性伪二维码：固定种子的随机点阵 + 三个定位角，扫不出内容。"""
    rng = random.Random(seed)
    cells = 21
    cell = size / cells
    if bg:
        draw.rectangle((x - 6, y - 6, x + size + 6, y + size + 6), fill=bg)
    for row in range(cells):
        for col in range(cells):
            if rng.random() < 0.44:
                draw.rectangle(
                    (
                        x + col * cell,
                        y + row * cell,
                        x + col * cell + cell,
                        y + row * cell + cell,
                    ),
                    fill=fg,
                )

    def finder(fx: float, fy: float) -> None:
        draw.rectangle((fx, fy, fx + 7 * cell, fy + 7 * cell), fill=fg)
        inner = (255, 255, 255) if bg is None else bg
        draw.rectangle(
            (fx + cell, fy + cell, fx + 6 * cell, fy + 6 * cell), fill=inner
        )
        draw.rectangle(
            (fx + 2 * cell, fy + 2 * cell, fx + 5 * cell, fy + 5 * cell), fill=fg
        )

    finder(x, y)
    finder(x + 14 * cell, y)
    finder(x, y + 14 * cell)


def _pseudo_barcode(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    width: float,
    height: float,
    seed: int,
    color,
) -> None:
    """装饰性伪条形码：固定种子的随机宽窄条，扫码枪读不出内容。"""
    rng = random.Random(seed)
    cursor = x
    while cursor < x + width - 6:
        bar = rng.choice((2, 3, 4, 6, 9))
        if rng.random() < 0.55:
            draw.rectangle((cursor, y, cursor + bar, y + height), fill=color)
        cursor += bar + rng.choice((2, 3, 4, 5))


def _daily_seed(data: CardData) -> int:
    """假码种子：取日期数字（当天固定、隔天变化），与随机数 rng 无关。"""
    digits = "".join(ch for ch in data.date_text if ch.isdigit())
    return int(digits) if digits else 0


def _bp_pill(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    fg,
    outline,
    outline_width: int = 3,
    padx: int = 12,
) -> None:
    """圆角药丸（描边式）：登机牌的「今日已打卡」状态。"""
    text_w = draw.textlength(text, font=font)
    ascent, descent = font.getmetrics()
    height = ascent + descent
    draw.rounded_rectangle(
        (
            cx - text_w / 2 - padx,
            cy - height / 2,
            cx + text_w / 2 + padx,
            cy + height / 2,
        ),
        radius=height / 2,
        outline=outline,
        width=outline_width,
    )
    _draw_ink_center(draw, cx, cy, text, font, fg)


def _render_boarding_content(
    overlay: Image.Image,
    data: CardData,
    settings: CardSettings,
    fontset: FontSet,
) -> None:
    """在整幅 RGBA 内容层上绘制登机牌：底图标题 + 磨砂面板信息 + 存根。"""
    draw = ImageDraw.Draw(overlay)
    values = data.placeholders()
    fallback_name = settings.text_value("fallback_name")
    seat_source = data.name if data.name.strip() else fallback_name
    seat = seat_for(seat_source, data.streak)
    values["seat"] = seat
    name = sanitize_name(data.name, fontset, fallback_name, 170, font_size=22)
    seed = _daily_seed(data)

    # ---- 底图标题（白描边，任意底图可读）----
    _draw_note_icon(overlay, 78, 64, 30)
    _draw_ink_top_stroked(
        draw,
        (122, 38),
        settings.text_value("airline_cn"),
        fontset.font(34, bold=True),
        COLOR_NAVY + (255,),
        3,
    )
    _draw_tracked(
        draw,
        (124, 82),
        settings.text_value("airline_en"),
        fontset.font(14),
        (90, 120, 155, 255),
        3,
        stroke_width=2,
    )

    # ---- 航班号药丸 ----
    flight = settings.text_value("flight_no")
    flight_font = fontset.font(20, bold=True)
    flight_w = draw.textlength(flight, font=flight_font)
    ascent, descent = flight_font.getmetrics()
    pill_h = ascent + descent + 12
    draw.rounded_rectangle(
        (
            830 - flight_w / 2 - 16,
            76 - pill_h / 2,
            830 + flight_w / 2 + 16,
            76 + pill_h / 2,
        ),
        radius=pill_h / 2,
        fill=COLOR_NAVY + (255,),
    )
    _draw_ink_center(draw, 830, 76, flight, flight_font, (255, 255, 255, 255))

    # ---- 过去 → 未来 ----
    route_font = fontset.font(40, bold=True)
    route_from = settings.text_value("route_from")
    route_to = settings.text_value("route_to")
    _draw_ink_top(draw, (566, 116), route_from, route_font, COLOR_NAVY + (255,))
    route_to_w = draw.textlength(route_to, font=route_font)
    _draw_ink_top(
        draw, (1104 - route_to_w, 116), route_to, route_font, COLOR_NAVY + (255,)
    )
    _dashed_line(draw, (660, 136), (1000, 136), 12, 9, COLOR_PERF + (255,), 3)
    _draw_plane_icon(
        overlay, 830, 136, 15, COLOR_BLUE_DEEP + (255,), halo=(255, 255, 255, 255)
    )
    date_text = f"{data.date_text} · {data.weekday_text}"
    date_font = fontset.font(17)
    date_w = draw.textlength(date_text, font=date_font)
    _draw_ink_top(
        draw, (830 - date_w / 2, 170), date_text, date_font, COLOR_SUB + (255,)
    )
    draw.line((566, 204, 1104, 204), fill=(170, 196, 222, 255), width=1)

    # ---- 信息栏：乘客 / 座位 / 里程 ----
    columns = (
        (566, settings.text_value("passenger_label"), name),
        (748, settings.text_value("seat_label"), seat),
        (930, settings.text_value("miles_label"), str(data.points)),
    )
    for x, label, value in columns:
        _draw_ink_top(draw, (x, 226), label, fontset.font(15), COLOR_SUB + (255,))
        _draw_ink_top(
            draw, (x, 254), value, fontset.font(22, bold=True), COLOR_NAVY + (255,)
        )

    # ---- 状态与奖励 ----
    _bp_pill(
        draw,
        618,
        318,
        settings.text_value("status_text"),
        fontset.font(16, bold=True),
        COLOR_GREEN_TEXT + (255,),
        COLOR_GREEN_TEXT + (255,),
        3,
    )
    bonus = format_text(settings.text_value("bonus_text"), values)
    bonus_font = fontset.font(16, bold=True)
    bonus_box = draw.textbbox((0, 0), bonus, font=bonus_font)
    draw.text(
        (690, 318 - (bonus_box[1] + bonus_box[3]) / 2),
        bonus,
        font=bonus_font,
        fill=COLOR_GREEN_TEXT + (255,),
    )
    slogan = format_text(settings.text_value("slogan"), values)
    _draw_ink_top(
        draw,
        (566, 358),
        slogan,
        fontset.font(15, bold=True),
        COLOR_GREEN_TEXT + (255,),
    )
    _draw_ink_top(
        draw,
        (566, 390),
        format_text(settings.text_value("fine_print"), values),
        fontset.font(14),
        COLOR_SUB + (255,),
    )
    _pseudo_barcode(draw, 880, 300, 224, 60, seed + 2, COLOR_NAVY + (255,))
    checkin_no = f"CHECK-IN NO. {data.date_text.replace('.', '')}-{data.points}"
    no_font = fontset.font(12)
    no_w = draw.textlength(checkin_no, font=no_font)
    _draw_ink_top(
        draw, (992 - no_w / 2, 366), checkin_no, no_font, COLOR_SUB + (255,)
    )

    # ---- 撕口虚线 + 存根 ----
    _dashed_line(
        draw,
        (BP_PERF_X, 46),
        (BP_PERF_X, 534),
        10,
        8,
        COLOR_PERF + (255,),
        3,
    )
    _draw_ink_top(
        draw,
        (1180, 54),
        settings.text_value("stub_title"),
        fontset.font(19, bold=True),
        COLOR_NAVY + (255,),
    )
    stub_name = sanitize_name(data.name, fontset, fallback_name, 108, font_size=16)
    stub_rows = (
        ("乘客", stub_name),
        ("航班", flight),
        ("日期", data.date_text),
        ("座位", seat),
        ("区间", f"{route_from}→{route_to}"),
    )
    row_y = 106
    for label, value in stub_rows:
        _draw_ink_top(draw, (1180, row_y), label, fontset.font(13), COLOR_SUB + (255,))
        _draw_ink_top(
            draw,
            (1232, row_y - 3),
            value,
            fontset.font(16, bold=True),
            COLOR_NAVY + (255,),
        )
        row_y += 52
    _pseudo_qr(draw, 1238, 372, 70, seed + 1, COLOR_NAVY + (255,), (240, 247, 252))
    _bp_pill(
        draw,
        1251,
        494,
        settings.text_value("status_text"),
        fontset.font(14, bold=True),
        COLOR_GREEN_TEXT + (255,),
        COLOR_GREEN_TEXT + (255,),
        2,
    )


def _compose_boarding(
    base: Image.Image,
    data: CardData,
    settings: CardSettings,
    fontset: FontSet,
) -> Image.Image:
    """登机牌票面：底图 + 面板投影 + 两块磨砂面板 + 内容层。"""
    shadow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    for box in (BP_MAIN_BOX, BP_STUB_BOX):
        x0, y0, x1, y1 = box
        shadow_draw.rounded_rectangle(
            (x0, y0 + 6, x1, y1 + 8),
            radius=BP_PANEL_RADIUS,
            fill=(30, 55, 85, 70),
        )
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    base.paste(shadow, (0, 0), shadow)

    for box in (BP_MAIN_BOX, BP_STUB_BOX):
        frost = _frosted_layer(base, box)
        mask = Image.new("L", (box[2] - box[0], box[3] - box[1]), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, mask.width, mask.height), radius=BP_PANEL_RADIUS, fill=255
        )
        base.paste(frost, (box[0], box[1]), mask)
        edge = ImageDraw.Draw(base)
        edge.rounded_rectangle(
            box, radius=BP_PANEL_RADIUS, outline=(255, 255, 255), width=2
        )

    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    _render_boarding_content(overlay, data, settings, fontset)
    base.paste(overlay, (0, 0), overlay)
    return base


def render_card(
    data: CardData,
    settings: CardSettings,
    rng: random.Random | None = None,
) -> bytes:
    """渲染签到卡片，返回 JPEG 字节；按 ``settings.layout`` 分发排版。"""
    if rng is None:
        rng = random.Random()
    fontset = find_fonts(settings.font_path)
    if settings.layout == "boarding":
        base = _pick_boarding_background(settings, rng)
        card = _compose_boarding(base, data, settings, fontset)
    else:
        base, side = pick_background(settings, rng)
        card = _compose_card(base, data, settings, fontset, side)
    buffer = io.BytesIO()
    card.save(buffer, "JPEG", quality=JPEG_QUALITY)
    return buffer.getvalue()
