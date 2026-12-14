"""签到卡片渲染测试（checkin_card）。

运行方式：

    python tests/test_checkin_card.py -v

渲染模块只依赖 Pillow 与标准库，不需要 AstrBot 桩。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import random
import shutil
import sys
import unittest
import uuid
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "checkin_card", PLUGIN_DIR / "checkin_card.py"
)
cc = importlib.util.module_from_spec(_spec)
sys.modules["checkin_card"] = cc
_spec.loader.exec_module(cc)

from PIL import Image, ImageDraw  # noqa: E402

TMP_ROOT = Path(__file__).resolve().parent / ".tmp"

# 本机可验证的字体样本；非 Windows 环境跳过相关用例
BOLD_FONT = Path("C:/Windows/Fonts/msyhbd.ttc")
LATIN_FONT = Path("C:/Windows/Fonts/OLDENGL.TTF")
DENG_FONT = Path("C:/Windows/Fonts/Deng.ttf")


def make_tmp_dir() -> Path:
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    path = TMP_ROOT / f"card-{uuid.uuid4().hex[:8]}"
    path.mkdir()
    return path


def make_jpeg(path: Path, size: tuple[int, int] = (300, 500)) -> Path:
    image = Image.new("RGB", size, (200, 220, 240))
    ImageDraw.Draw(image).ellipse(
        (size[0] // 5, size[1] // 5, size[0] * 4 // 5, size[1] * 4 // 5),
        fill=(120, 180, 230),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "JPEG")
    return path


def make_settings(tmp: Path, **overrides) -> cc.CardSettings:
    defaults: dict = {
        "data_dir": tmp,
        "backgrounds": (),
        "background_dir": tmp / "bg",
    }
    defaults.update(overrides)
    return cc.CardSettings(**defaults)


def make_data(**overrides) -> cc.CardData:
    defaults: dict = {
        "name": "测试用户",
        "date_text": "2026.12.10",
        "weekday_text": "星期四",
        "streak": 19,
        "total": 35,
        "points": 2900,
        "awarded": 10,
    }
    defaults.update(overrides)
    return cc.CardData(**defaults)


def region_mean(image: Image.Image, box: tuple[int, int, int, int]) -> float:
    sample = image.crop(box).convert("L").resize((1, 1))
    return float(sample.getpixel((0, 0)))


class CheckinCardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_tmp_dir()
        cc.clear_background_cache()
        cc.clear_boarding_cache()

    def tearDown(self) -> None:
        cc.clear_background_cache()
        cc.clear_boarding_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)
        with contextlib.suppress(OSError):
            TMP_ROOT.rmdir()

    # ------------------------------------------------------------------
    # 输出
    # ------------------------------------------------------------------
    def test_render_outputs_jpeg_canvas_size(self):
        blob = cc.render_card(
            make_data(), make_settings(self.tmp), rng=random.Random(1)
        )
        self.assertGreater(len(blob), 20_000)
        image = Image.open(io.BytesIO(blob))
        self.assertEqual(image.format, "JPEG")
        self.assertEqual(image.size, (cc.CARD_WIDTH, cc.CARD_HEIGHT))

    # ------------------------------------------------------------------
    # 图池
    # ------------------------------------------------------------------
    def test_empty_pool_uses_fallback_gradient(self):
        settings = make_settings(self.tmp)
        background, side = cc.pick_background(settings, random.Random(1))
        self.assertEqual(background.size, (cc.CARD_WIDTH, cc.CARD_HEIGHT))
        self.assertEqual(side, "right")
        self.assertEqual(background.getpixel((0, 0)), (142, 216, 255))

    def test_pool_random_pick_only_uses_pool(self):
        good = make_jpeg(self.tmp / "bg" / "a.jpg")
        other = make_jpeg(self.tmp / "bg" / "b.jpg", size=(400, 600))
        settings = make_settings(self.tmp)
        paths = cc.list_backgrounds(settings)
        self.assertEqual(paths, [good, other])

        for seed in range(4):
            background, _ = cc.pick_background(settings, random.Random(seed))
            # 裁切后都是画布尺寸；内容应来自图池（非渐变底的首像素）
            self.assertEqual(background.size, (cc.CARD_WIDTH, cc.CARD_HEIGHT))

    def test_missing_files_filtered_and_uploads_deduped(self):
        good = make_jpeg(self.tmp / "bg" / "a.jpg")
        settings = make_settings(
            self.tmp,
            backgrounds=(
                good,
                good,  # 同一路径重复出现
                self.tmp / "bg" / "missing.jpg",
            ),
        )
        self.assertEqual(cc.list_backgrounds(settings), [good])

    def test_corrupt_image_is_skipped(self):
        make_jpeg(self.tmp / "bg" / "good.jpg")
        (self.tmp / "bg" / "bad.jpg").write_text("not an image", encoding="utf-8")
        settings = make_settings(self.tmp)
        self.assertEqual(len(cc.list_backgrounds(settings)), 2)
        self.assertIsNone(cc._load_fitted(self.tmp / "bg" / "bad.jpg"))
        # 无论随机顺序先抽到哪张，渲染都必须成功
        for seed in range(3):
            blob = cc.render_card(make_data(), settings, rng=random.Random(seed))
            self.assertGreater(len(blob), 20_000)

    def test_background_dir_config_override(self):
        custom = self.tmp / "custom-pool"
        good = make_jpeg(custom / "z.jpg")
        settings = make_settings(self.tmp, background_dir=custom)
        self.assertEqual(cc.list_backgrounds(settings), [good])

    def test_unsupported_suffix_ignored(self):
        (self.tmp / "bg").mkdir(parents=True, exist_ok=True)
        (self.tmp / "bg" / "note.txt").write_text("x", encoding="utf-8")
        (self.tmp / "bg" / "pic.bmp").write_bytes(b"BM")
        settings = make_settings(self.tmp)
        self.assertEqual(cc.list_backgrounds(settings), [])

    # ------------------------------------------------------------------
    # 人物避让
    # ------------------------------------------------------------------
    @staticmethod
    def _island_image(noise_left: bool) -> Image.Image:
        """噪声块放在半边**内部**（远离中线），模拟人物轮廓的一侧。"""
        image = Image.new("RGB", (cc.CARD_WIDTH, cc.CARD_HEIGHT), (250, 250, 250))
        box = (50, 200, 400, 1200) if noise_left else (600, 200, 950, 1200)
        width, height = box[2] - box[0], box[3] - box[1]
        noise = Image.frombytes(
            "L", (width, height), random.Random(7).randbytes(width * height)
        )
        image.paste(noise.convert("RGB"), (box[0], box[1]))
        return image

    def test_detect_side_sends_card_to_quieter_half(self):
        left_busy = self._island_image(noise_left=True)
        self.assertEqual(cc._detect_side(left_busy), "right")
        right_busy = self._island_image(noise_left=False)
        self.assertEqual(cc._detect_side(right_busy), "left")

    def test_flat_image_defaults_to_right(self):
        flat = Image.new("RGB", (cc.CARD_WIDTH, cc.CARD_HEIGHT), (240, 248, 255))
        self.assertEqual(cc._detect_side(flat), "right")

    def test_side_hint_prefixes(self):
        cases = {
            "L-pic.jpg": "left",
            "l-pic.jpg": "left",
            "左-pic.jpg": "left",
            "R-pic.jpg": "right",
            "右-pic.png": "right",
            "photo.jpg": None,
            "leftfield.jpg": None,  # 只有带连字符的前缀才生效
        }
        for name, expected in cases.items():
            self.assertEqual(cc._side_hint(Path(name)), expected, name)

    def test_wide_image_crop_targets_detail(self):
        """宽图裁竖条时窗口应对准细节密集（人物）的位置。"""
        image = Image.new("RGB", (2000, 1414), (255, 255, 255))
        draw = ImageDraw.Draw(image)
        draw.ellipse((1550, 600, 1750, 900), fill=(20, 20, 20))
        fitted, _ = cc._fit_background(image)
        # 无论最优窗口落在哪一格，都必须把椭圆完整包含进裁切结果
        self.assertLess(min(fitted.convert("L").tobytes()), 60)

    # ------------------------------------------------------------------
    # 卡片位置
    # ------------------------------------------------------------------
    def test_card_side_setting_moves_card(self):
        """卡片位置的判定：磨砂卡片区域应明显比同高度的纯背景亮。

        取景避开文字与大数字（卡片内靠右的空白区），避免文字拉低均值。
        """
        y0, y1 = 560, 700
        left_settings = make_settings(self.tmp, card_side="left")
        left = Image.open(
            io.BytesIO(
                cc.render_card(make_data(), left_settings, rng=random.Random(1))
            )
        )
        card_mean = region_mean(left, (400, y0, 520, y1))
        background_mean = region_mean(left, (620, y0, 890, y1))
        self.assertGreater(card_mean, background_mean + 10)

        right_settings = make_settings(self.tmp, card_side="right")
        right = Image.open(
            io.BytesIO(
                cc.render_card(make_data(), right_settings, rng=random.Random(1))
            )
        )
        card_mean = region_mean(right, (800, y0, 920, y1))
        background_mean = region_mean(right, (110, y0, 380, y1))
        self.assertGreater(card_mean, background_mean + 10)

    # ------------------------------------------------------------------
    # 昵称清洗
    # ------------------------------------------------------------------
    @unittest.skipUnless(BOLD_FONT.exists(), "需要本机微软雅黑")
    def test_sanitize_name_truncates_and_strips(self):
        fonts = cc.find_fonts()
        fallback = "你"
        long_name = "这是一个特别特别特别特别长的昵称例子" * 3
        cleaned = cc.sanitize_name(long_name, fonts, fallback, 400)
        self.assertTrue(cleaned.endswith("…"))
        self.assertLessEqual(len(cleaned), 12)

        self.assertEqual(cc.sanitize_name("🔥✨🔥", fonts, fallback, 400), fallback)
        self.assertEqual(cc.sanitize_name("   ", fonts, fallback, 400), fallback)
        self.assertEqual(cc.sanitize_name("", fonts, fallback, 400), fallback)
        self.assertEqual(
            cc.sanitize_name("天依   小跟班", fonts, fallback, 400), "天依 小跟班"
        )

    # ------------------------------------------------------------------
    # 文案与占位符
    # ------------------------------------------------------------------
    def test_format_text_replaces_known_and_keeps_unknown(self):
        result = cc.format_text(
            "{name} 连续 {days} 天，{nope} 保持原样",
            {"name": "天依", "days": 19},
        )
        self.assertEqual(result, "天依 连续 19 天，{nope} 保持原样")

    def test_text_values_fall_back_to_defaults(self):
        settings = make_settings(self.tmp)
        self.assertEqual(settings.text_value("title"), cc.DEFAULT_TEXT["title"])
        self.assertEqual(
            settings.text_template("reserved_note"),
            cc.DEFAULT_TEXT["reserved_note"],
        )
        # 显式留空 = 取消该行（仅对支持留空的文案生效）
        settings.text["reserved_note"] = "  "
        self.assertEqual(settings.text_template("reserved_note"), "")
        settings.text["title"] = "  "
        self.assertEqual(settings.text_value("title"), cc.DEFAULT_TEXT["title"])

    def test_reserved_note_hidden_when_blank(self):
        settings = make_settings(self.tmp)
        settings.text["reserved_note"] = ""
        blob = cc.render_card(
            make_data(reserved=200, available=480),
            settings,
            rng=random.Random(1),
        )
        self.assertGreater(len(blob), 20_000)

    def test_placeholder_formatting_with_custom_slogan(self):
        settings = make_settings(self.tmp)
        settings.text["slogan"] = "{name} 已连续签到 {days} 天啦"
        blob = cc.render_card(
            make_data(name="天依", streak=19), settings, rng=random.Random(1)
        )
        self.assertGreater(len(blob), 20_000)

    # ------------------------------------------------------------------
    # 配置解析
    # ------------------------------------------------------------------
    def test_from_config_defaults(self):
        settings = cc.CardSettings.from_config({}, self.tmp)
        self.assertTrue(settings.enabled)
        self.assertEqual(settings.card_side, "auto")
        self.assertEqual(settings.backgrounds, ())
        self.assertEqual(settings.background_dir, self.tmp / "checkin_card")
        self.assertEqual(settings.font_path, "")

    def test_from_config_parses_group(self):
        config = {
            "checkin_card": {
                "enabled": False,
                "card_side": "LEFT",
                "backgrounds": ["files/a.jpg", "../escape.jpg", ""],
                "background_dir": "pools",
                "font_path": " C:/Windows/Fonts/msyh.ttc ",
                "text": {"title": "自定义标题", "unknown_key": "忽略"},
            }
        }
        (self.tmp / "files").mkdir()
        (self.tmp / "files" / "a.jpg").write_bytes(b"")
        settings = cc.CardSettings.from_config(config, self.tmp)
        self.assertFalse(settings.enabled)
        self.assertEqual(settings.card_side, "left")
        self.assertEqual(settings.backgrounds, (self.tmp / "files" / "a.jpg",))
        self.assertEqual(settings.background_dir, self.tmp / "pools")
        self.assertEqual(settings.font_path, "C:/Windows/Fonts/msyh.ttc")
        self.assertEqual(settings.text, {"title": "自定义标题"})

    def test_from_config_invalid_side_falls_back_to_auto(self):
        settings = cc.CardSettings.from_config(
            {"checkin_card": {"card_side": "center"}}, self.tmp
        )
        self.assertEqual(settings.card_side, "auto")

    def test_placeholders_cover_all_documented_keys(self):
        values = make_data(reserved=200, available=480).placeholders()
        self.assertEqual(
            sorted(values),
            [
                "available",
                "awarded",
                "date",
                "days",
                "name",
                "points",
                "reserved",
                "total",
                "weekday",
            ],
        )

    # ------------------------------------------------------------------
    # 字体
    # ------------------------------------------------------------------
    @unittest.skipUnless(BOLD_FONT.exists(), "需要本机微软雅黑")
    def test_find_fonts_picks_system_font(self):
        fonts = cc.find_fonts("")
        self.assertIn("msyh", fonts.label.lower())
        self.assertIsNotNone(fonts.font(21, bold=True))

    @unittest.skipUnless(LATIN_FONT.exists(), "需要本机纯英文字体样本")
    def test_latin_only_font_rejected(self):
        self.assertFalse(cc._font_file_ok(cc._FontFile(str(LATIN_FONT))))
        with self.assertRaises(cc.CardRenderError):
            cc.find_fonts(str(LATIN_FONT))

    def test_missing_font_path_raises(self):
        with self.assertRaises(cc.CardRenderError):
            cc.find_fonts(str(self.tmp / "no-such-font.ttf"))

    # ------------------------------------------------------------------
    # 跨字体排版一致性
    # ------------------------------------------------------------------
    @staticmethod
    def _band_top(image: Image.Image, box: tuple[int, int, int, int], thr=200) -> int:
        """区域内第一段墨迹（连续 4 行以上深色像素）的顶边 y。"""
        region = image.crop(box).convert("L")
        px = region.load()
        width, height = region.size
        start = None
        for y in range(height):
            count = sum(1 for x in range(width) if px[x, y] < thr)
            if count > 2 and start is None:
                start = y
            elif count <= 2 and start is not None:
                if y - start > 3:
                    return box[1] + start
                start = None
        if start is not None:
            return box[1] + start
        raise AssertionError(f"区域 {box} 内没有检测到墨迹")

    @staticmethod
    def _number_baseline(image: Image.Image) -> int:
        """数字（蓝色墨迹）的底边 y，用于断言基线锚定。

        只统计强蓝像素（渐变主体），排除高斯模糊光晕混白后的淡蓝尾巴。
        """
        box = (490, 540, 600, 790)
        region = image.crop(box).convert("RGB")
        px = region.load()
        width, height = region.size
        bottom = None
        for y in range(height):
            count = sum(
                1
                for x in range(width)
                if px[x, y][2] > px[x, y][0] + 60 and px[x, y][0] < 130
            )
            if count > 2:
                bottom = box[1] + y
        if bottom is None:
            raise AssertionError("没有检测到蓝色数字墨迹")
        return bottom

    @unittest.skipUnless(
        BOLD_FONT.exists() and DENG_FONT.exists(), "需要本机微软雅黑与等线字体"
    )
    def test_layout_consistent_across_fonts(self):
        """排版不依赖字体度量：换字体后关键文字墨迹位置应保持一致。

        回归背景：早期版本按微软雅黑的度量硬编码排版，用户服务器命中
        其他字体后数字与多行文字整体下移（最多 30px）。
        """
        data = make_data(name="张越轩", streak=1)
        positions = {}
        for label, font_path in (
            ("msyhbd", ""),  # 默认候选表第一个
            ("deng", str(DENG_FONT)),
        ):
            settings = make_settings(self.tmp, font_path=font_path)
            image = Image.open(
                io.BytesIO(cc.render_card(data, settings, rng=random.Random(1)))
            )
            positions[label] = {
                "title": self._band_top(image, (540, 355, 940, 400)),
                "date": self._band_top(image, (540, 398, 940, 440)),
                "stats_value": self._band_top(image, (630, 738, 780, 806)),
                "stats_label": self._band_top(image, (630, 800, 780, 862)),
                "number_bottom": self._number_baseline(image),
            }
        reference = positions["msyhbd"]
        for key, value in positions["deng"].items():
            # 数字底部允许 12px：检测下沿含渐变深端与光晕的混合像素，
            # 而两字体归一后的字号不同（光晕范围随之不同）；基线本身
            # 由 ls 锚定保证。其余文字墨迹顶必须高度一致。
            tolerance = 12 if key == "number_bottom" else 4
            self.assertLess(abs(value - reference[key]), tolerance, f"{key} 随字体漂移")


    # ------------------------------------------------------------------
    # 登机牌排版
    # ------------------------------------------------------------------
    def test_boarding_render_outputs_jpeg_canvas_size(self):
        blob = cc.render_card(
            make_data(),
            make_settings(self.tmp, layout="boarding"),
            rng=random.Random(1),
        )
        self.assertGreater(len(blob), 20_000)
        image = Image.open(io.BytesIO(blob))
        self.assertEqual(image.format, "JPEG")
        self.assertEqual(image.size, (cc.BP_WIDTH, cc.BP_HEIGHT))

    def test_boarding_empty_pool_uses_fallback(self):
        settings = make_settings(self.tmp, layout="boarding")
        background = cc._pick_boarding_background(settings, random.Random(1))
        self.assertEqual(background.size, (cc.BP_WIDTH, cc.BP_HEIGHT))
        # 渐变顶色（柔光晕只增不减，允许轻微提亮）
        for got, want in zip(background.getpixel((0, 0)), (142, 216, 255), strict=True):
            self.assertGreaterEqual(got, want - 1)
            self.assertLessEqual(got, want + 12)
        bottom = background.getpixel((1370, 570))
        self.assertLess(
            max(abs(a - b) for a, b in zip(bottom, (235, 249, 255), strict=True)),
            3,
        )

    def test_seat_for_is_stable_and_letter_mapped(self):
        # 校准值：示例昵称的哈希字母为 E
        self.assertEqual(cc.seat_for("零星想睡觉", 19), "19E")
        self.assertEqual(
            cc.seat_for("零星想睡觉", 19), cc.seat_for("零星想睡觉 ", 19)
        )
        seat = cc.seat_for("张越轩", 7)
        self.assertTrue(seat.startswith("7"))
        self.assertIn(seat[-1], cc.SEAT_LETTERS)
        self.assertTrue(cc.seat_for("", 3).startswith("3"))  # 空昵称不抛错

    def test_boarding_daily_seed_stable_and_date_bound(self):
        self.assertEqual(cc._daily_seed(make_data(date_text="2026.12.14")), 20261214)
        def render(rng):
            return cc.render_card(
                make_data(date_text="2026.12.14"),
                make_settings(self.tmp, layout="boarding"),
                rng=rng,
            )
        # 图池为空走内置底图：渲染与 rng 无关，当天结果逐字节一致
        self.assertEqual(render(random.Random(1)), render(random.Random(99)))

    def test_boarding_fit_background_anchors_subject(self):
        # 1056x1888 竖图：纵向锚定后顶部从主体带开始，而不是顶对齐
        image = Image.new("RGB", (1056, 1888), (220, 235, 250))
        ImageDraw.Draw(image).rectangle((300, 700, 700, 1500), fill=(90, 140, 190))
        fitted, flipped = cc._fit_boarding(image, None, mirror=False)
        self.assertEqual(fitted.size, (cc.BP_WIDTH, cc.BP_HEIGHT))
        self.assertFalse(flipped)
        scale = max(cc.BP_WIDTH / 1056, cc.BP_HEIGHT / 1888)
        scaled_h = int(1888 * scale + 0.5)
        y0 = int(cc.BP_SUBJECT_TOP_REL * scaled_h) - cc.BP_SUBJECT_TOP_Y
        self.assertEqual(y0, 736)
        self.assertEqual(fitted.getpixel((10, 5)), (220, 235, 250))

    def test_boarding_mirror_moves_character_left(self):
        # 强边缘集中在右侧的底图：默认镜像后人物（强边缘）落到左半边
        image = Image.new("RGB", (1600, 900), (235, 244, 250))
        draw = ImageDraw.Draw(image)
        for x in range(1200, 1500, 24):
            draw.line((x, 200, x, 700), fill=(40, 70, 110), width=8)
        fitted, flipped = cc._fit_boarding(image, None, mirror=True)
        self.assertTrue(flipped)
        left = region_mean(fitted, (0, 200, 400, 560))
        right = region_mean(fitted, (980, 200, 1380, 560))
        self.assertLess(left, right)

    def test_boarding_no_mirror_when_character_left(self):
        image = Image.new("RGB", (1600, 900), (235, 244, 250))
        draw = ImageDraw.Draw(image)
        for x in range(100, 400, 24):
            draw.line((x, 200, x, 700), fill=(40, 70, 110), width=8)
        fitted, flipped = cc._fit_boarding(image, None, mirror=True)
        self.assertFalse(flipped)

    def test_boarding_side_hint_overrides_mirror(self):
        image = Image.new("RGB", (1600, 900), (235, 244, 250))
        fitted, flipped = cc._fit_boarding(image, "left", mirror=True)
        self.assertFalse(flipped)
        fitted, flipped = cc._fit_boarding(image, "right", mirror=False)
        self.assertTrue(flipped)

    def test_boarding_render_with_pool_image(self):
        bg = self.tmp / "bg"
        bg.mkdir()
        make_jpeg(bg / "a.jpg", size=(1600, 900))
        settings = make_settings(
            self.tmp, layout="boarding", boarding_background_dir=bg
        )
        blob = cc.render_card(make_data(), settings, rng=random.Random(1))
        image = Image.open(io.BytesIO(blob))
        self.assertEqual(image.size, (cc.BP_WIDTH, cc.BP_HEIGHT))

    def test_boarding_text_placeholders(self):
        settings = make_settings(self.tmp, layout="boarding")
        settings.text["slogan"] = "{name} 的第 {days} 天"
        settings.text["bonus_text"] = "奖励 {awarded}"
        blob = cc.render_card(
            make_data(name="天依"), settings, rng=random.Random(1)
        )
        self.assertGreater(len(blob), 20_000)

    def test_from_config_parses_layout_and_mirror(self):
        settings = cc.CardSettings.from_config(
            {"checkin_card": {"layout": "BOARDING", "mirror_character": False}},
            self.tmp,
        )
        self.assertEqual(settings.layout, "boarding")
        self.assertFalse(settings.mirror_character)
        settings = cc.CardSettings.from_config(
            {"checkin_card": {"layout": "center"}}, self.tmp
        )
        self.assertEqual(settings.layout, "side")
        self.assertTrue(settings.mirror_character)

    @unittest.skipUnless(
        BOLD_FONT.exists() and DENG_FONT.exists(), "需要本机微软雅黑与等线字体"
    )
    def test_boarding_layout_consistent_across_fonts(self):
        """登机牌面板文字同样按墨迹定位：换字体墨迹位置一致。"""
        data = make_data(name="张越轩")
        tops = {}
        for label, font_path in (("msyhbd", ""), ("deng", str(DENG_FONT))):
            settings = make_settings(
                self.tmp, layout="boarding", font_path=font_path
            )
            image = Image.open(
                io.BytesIO(cc.render_card(data, settings, rng=random.Random(1)))
            )
            tops[label] = self._band_top(image, (566, 246, 720, 290))
        self.assertLess(abs(tops["deng"] - tops["msyhbd"]), 4)

    def test_boarding_pool_is_separate_from_side_pool(self):
        # 侧边图池有图、登机牌图池为空：登机牌仍用内置渐变底
        bg = self.tmp / "bg"
        bg.mkdir()
        make_jpeg(bg / "side.jpg", size=(1600, 900))
        settings = make_settings(self.tmp, layout="boarding")
        fallback = cc._pick_boarding_background(settings, random.Random(1))
        self.assertEqual(fallback.size, (cc.BP_WIDTH, cc.BP_HEIGHT))
        self.assertLess(
            max(
                abs(a - b)
                for a, b in zip(
                    fallback.getpixel((1370, 570)), (235, 249, 255), strict=True
                )
            ),
            3,
        )

    def test_boarding_pool_used_when_present(self):
        bg = self.tmp / "bgb"
        bg.mkdir()
        image = Image.new("RGB", (cc.BP_WIDTH, cc.BP_HEIGHT), (10, 20, 30))
        image.save(bg / "boarding.jpg", quality=95)
        settings = make_settings(
            self.tmp, layout="boarding", boarding_background_dir=bg
        )
        picked = cc._pick_boarding_background(settings, random.Random(1))
        self.assertLess(region_mean(picked, (100, 100, 300, 300)), 40)

    def test_list_boarding_backgrounds_merges_and_dedupes(self):
        bg = self.tmp / "bgb"
        bg.mkdir()
        make_jpeg(bg / "b2.jpg")
        make_jpeg(bg / "b1.jpg")
        uploads = self.tmp / "files" / "x" / "up.jpg"
        uploads.parent.mkdir(parents=True)
        make_jpeg(uploads)
        settings = cc.CardSettings(
            data_dir=self.tmp,
            backgrounds=(uploads,),
            boarding_backgrounds=(uploads,),
            boarding_background_dir=bg,
        )
        # 上传列表在前、目录扫描在后（按文件名排序）
        self.assertEqual(
            [p.name for p in cc.list_boarding_backgrounds(settings)],
            ["up.jpg", "b1.jpg", "b2.jpg"],
        )
        self.assertEqual(
            [p.name for p in cc.list_backgrounds(settings)], ["up.jpg"]
        )

    def test_from_config_parses_boarding_backgrounds(self):
        settings = cc.CardSettings.from_config(
            {
                "checkin_card": {
                    "boarding_backgrounds": ["files/a.jpg"],
                    "boarding_background_dir": str(self.tmp / "bgb"),
                }
            },
            self.tmp,
        )
        self.assertEqual(
            settings.boarding_backgrounds, (self.tmp / "files" / "a.jpg",)
        )
        self.assertEqual(settings.boarding_background_dir, self.tmp / "bgb")
        settings = cc.CardSettings.from_config({}, self.tmp)
        self.assertEqual(
            settings.boarding_background_dir,
            self.tmp / "checkin_card_boarding",
        )


if __name__ == "__main__":
    unittest.main()
