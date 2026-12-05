"""全站「墨夜极光」浅色主题生成器（2026-12-04，见 design/DESIGN.md）。

与 scripts/ember-dark-gen.py、scripts/plaster-gen.py 共用同一套 CSS 解析，只换颜色映射和形状规则：
把现有浅色样式里的每一条颜色声明，按墨夜极光色板换算后输出到 `.theme-aurora`（挂在 <html> 上）作用域下。
  * 纯白                              -> 纯白（卡片、面板、输入框）
  * 浅灰（明度 90–99.5）              -> 冷中性浅灰，和页面底色 #F4F5F7、浅灰 #ECEEF2 同一族
  * 其余中性色、文字                  -> 冷中性色，明度不变
  * 蓝、紫、青、青柠等彩色             -> 中等明度的实色变成墨黑 #14161C（主按钮、链接、选中态），浅色底变成 #ECEEF2
  * 绿色（成功）、红橙琥珀（出错、提醒） -> 原样保留
  * 阴影                              -> 冷中性 rgb(15 25 40)
形状：按钮类圆角 → 胶囊；带底色的卡片类小圆角 → 14px（≤8px 的原值）或 20px。字重不收轻（国内视觉语言：标题要粗）。
输出：
  * app/aurora.generated.css                  —— 全局样式（app/*.css）的映射
  * 每个 *.module.css 末尾的 aurora:start/end 块 —— 该模块的映射（:global(.theme-aurora) 作用域）
浅色样式改动后重新运行即可：python3 -I scripts/aurora-gen.py .
"""
import colorsys, importlib.util, os, re, sys

ROOT = sys.argv[1]
_spec = importlib.util.spec_from_file_location('ember_dark_gen', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ember-dark-gen.py'))
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

INK = (20, 22, 28)        # #14161C
HUE = 220 / 360           # 冷中性色相
lstar, from_lstar, fmt = gen.lstar, gen.from_lstar, gen.fmt


def neutral(L, a):
    if L >= 99.5:
        return fmt(255, 255, 255, a)
    if L >= 90:
        # 浅灰压到 #F4F5F7（L*≈96.5）到 #E6E8EC（L*≈92）之间
        L = 92 + (L - 90) * (4.5 / 9.5)
    return fmt(*from_lstar(L, HUE, 0.08), a)


def conv(r, g, b, a, role):
    h, _, _ = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    hue, L = h * 360, lstar(r, g, b)
    chroma = max(r, g, b) - min(r, g, b)
    if role == 'shadow':
        return fmt(255, 255, 255, a) if L > 70 else fmt(15, 25, 40, a)
    warm = chroma > 40 and (hue < 50 or hue > 330)
    green = chroma > 40 and 85 <= hue <= 175
    if green or warm:
        return fmt(r, g, b, a)
    if chroma > 40:  # 蓝、紫、青、青柠……品牌色一律换成墨黑
        if a is not None and a < 0.35:
            return fmt(*INK, round(a * 0.75, 3))
        if L >= 80:
            return neutral(min(L, 96), a)
        return fmt(*INK, a)
    return neutral(L, a)


BUTTONISH, NOT_BUTTON, POSITIONED = gen.BUTTONISH, gen.NOT_BUTTON, gen.POSITIONED


def shape(prelude, body):
    extra = []
    bg = re.search(r'(?:^|;)\s*background(-color)?\s*:', ';' + body)
    m = re.search(r'(?:^|;)\s*border-radius\s*:\s*([\d.]+)px\s*(?:;|$)', ';' + body)
    last = [x.strip().split(' ')[-1] for x in prelude.split(',')]
    if m:
        r = float(m.group(1))
        if 0 < r <= 14 and all(BUTTONISH.search(x) and not NOT_BUTTON.search(x) for x in last):
            extra.append('border-radius:999px')
        elif bg and 6 <= r <= 18 and not any(BUTTONISH.search(x) for x in last):
            extra.append('border-radius:%dpx' % (14 if r <= 8 else 20))
    return extra


gen.conv = conv

# 字号收进 DESIGN.md 的字阶（2026-12-04 内页重做）：旧样式里大量 9–11px、13px、15px 等零碎字号，
# 统一成 12 / 14 / 16 / 20（≤24px 的才动；更大的标题和数字由各页面手调）。每条带字号的规则都输出，不论有没有颜色。
FONT_SIZE = re.compile(r'^\s*font-size\s*:\s*([\d.]+)(px|rem)\s*(!important)?\s*$', re.I)


def type_scale(px):
    if px <= 0 or px > 24:
        return None
    if px <= 12.4:
        return 12
    if px <= 14.6:
        return 14
    if px <= 17.4:
        return 16
    return 20


def sizes(body):
    out = []
    for d in gen.split_top(body, ';'):
        m = FONT_SIZE.match(d)
        if not m:
            continue
        px = float(m.group(1)) * (16 if m.group(2).lower() == 'rem' else 1)
        to = type_scale(px)
        if to is not None and abs(to - px) > 0.01:
            out.append('font-size:%dpx%s' % (to, ' !important' if m.group(3) else ''))
    return out


_decls = gen.decls


def decls(body, prelude=''):
    out = _decls(body, prelude)
    return out + sizes(body) if prelude else out

gen.decls = decls
gen.shape = shape
gen.weight = lambda body: []
gen.OWN_DARK_DIRS = ('/components/video-studio/', '/components/video-replica/')  # 视频复刻工作台自带浅色样式（12-05 上线），不映射
AURORA = ('/* aurora:start — 由 scripts/aurora-gen.py 生成，请勿手改 */', '/* aurora:end */')
if AURORA not in gen.THEME_BLOCKS:
    gen.THEME_BLOCKS.append(AURORA)
gen.SCOPE = '.theme-aurora'
gen.START, gen.END = AURORA
gen.OUT = os.path.join(ROOT, 'app/aurora.generated.css')
gen.OWN = set(gen.OWN) | {'app/aurora.css', 'app/aurora.generated.css', 'app/plaster.css', 'app/plaster.generated.css'}
gen.HEADER = ('/* 全站「墨夜极光」浅色主题——由 scripts/aurora-gen.py 从现有浅色样式自动映射生成，请勿手改。\n'
              '   手调覆盖写在 app/aurora.css，规范见 design/DESIGN.md。 */\n')
gen.run()
