#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""救援面板（F3）：PeaseBar 的核心 UI。

交互（验收标准见 docs/DEVELOPMENT.md F3/F4/F5）：
- 左键控制图标或全局快捷键 ⌥⌘B → 面板出现在控制图标正下方（居中锚定）；
- **只列被隐藏的图标、且只有一张干净的网格**（照 Thaw 的 overflow 面板：
  无头部标题、无分区标题、无底部按钮，图标居中排布）：
  弹窗显示区（SECTION_HIDDEN）+ 逻辑上在菜单栏但此刻被系统收纳/刘海遮挡的项；
  永久隐藏区不展示；全空时给一行空态提示；
- 单击面板内图标 → 触发真实图标（左键语义），面板随即收起；
  右键 → 同一链路但 prefer_menu：支持 AXShowMenu 的先弹原生状态菜单
  （格子是裸 NSButton，默认只在左键发 action，右键必须子类接住，
  2026-11-25 报障「弹窗里右键图标没反应」）；
- 分区编辑不在本面板进行（参照 Thaw：编辑在设置窗口），右键控制图标 →「设置…」；
- 「展开/收起收纳区」联动原生收纳按钮（F12）已移到控制图标右键菜单——面板本体不留按钮；
- 失焦自动收回（全局鼠标监听，T19）+ 超时自动收回（F5，默认 8s，config.json 可改，0=不超时）。

性能（T98，用户反馈「点一下卡半天、连点卡死」的修法）：
- 盘点 + 全屏截图像素是重活（最坏秒级），绝不在点击后的主线程同步跑：
  show() 用上一次数据快照**立即渲染**，随后后台线程重新采集，采完回主线程就地更新；
- _collecting 标志防重入：连点只切显隐，不会排队多份采集把主线程事件压垮；
- app.py 启动即 prewarm()，第一次点开也有快照可用。

实现要点：
- 图标位图由 capture 模块截条带裁剪而来，需「屏幕录制」权限；缺权限或抓取失败
  时用兜底图标（App 图标/系统模块 SF 符号）顶上，**格子上永远只有图标、不出名字**
  （照 Thaw 的 OverflowFallbackIcon 思路）；名字只在悬停提示里；
- 分区编辑不在本面板做（参照 Thaw），这里只负责找回并触发图标；
- **面板尺寸按内容收缩**（Thaw ThawBar.resizeToContent：窗口尺寸 = 内容理想尺寸）：
  旧版固定 468 宽，7 个图标摊在两侧各留 60pt 空白，用户问「弹框那么大干啥」；
  现在列宽跟最宽的那张图走、面板宽跟实际列数走，首格 x 恒等于 EDGE；
- borderless NSPanel 默认不能成为 key 窗口，用 KeyPanel 子类放开 canBecomeKey；
- 失焦收回不依赖 key 窗口状态（合成事件场景激活是半吊子，T19）；
- 坐标转换：控制图标 frame 是全局 CG 坐标（左上原点），面板定位前转 AppKit。
"""
from AppKit import (
    NSApp,
    NSButton,
    NSColor,
    NSEvent,
    NSEventMaskLeftMouseDown,
    NSFont,
    NSImageOnly,
    NSImageScaleProportionallyDown,
    NSMakeRect,
    NSPanel,
    NSScreen,
    NSTextField,
    NSView,
    NSVisualEffectBlendingModeBehindWindow,
    NSVisualEffectMaterialPopover,
    NSVisualEffectView,
    NSWindowStyleMaskBorderless,
)
from Foundation import (NSMakePoint, NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer)
import objc
import threading
import time

from peasebar import capture, ccnative, inventory, sections, trigger
from peasebar.i18n import t as tr

# 面板几何：单张干净网格（Thaw 式），紧凑版参数（用户定调：一排多放几枚、
# 别稀稀拉拉）——格子只比菜单栏图标本身略大，间隙压到 2pt。
# Phase 9 口径：宽度不再写死，由 grid_layout() 按内容算（见文件头「面板尺寸按内容收缩」）。
PANEL_MAX_W = 560  # 宽度上限：放宽后一排能容 12 枚（原本 468 只容得下 9 枚，11 枚就拆两行）
PANEL_MIN_W = 54   # 下限：一格宽 34 + 2×EDGE 正好贴边（单枚图标也不留大空白）
EMPTY_W = 200      # 空态只有一行提示，给个固定小宽度
GRID_COLS = 12     # 列数上限（实际列数还会被列宽再压）
CELL_W, CELL_H = 34, 32  # 列宽/行高下限：菜单栏图标约 22～24pt，只留最小呼吸感
CELL_MAX_W = 84    # 列宽上限：宽条（网速/温度这类）撑到这就够了
CELL_GAP = 2
CELL_PAD = 4       # 图标左右各留的内边距
EDGE = 10
EMPTY_H = 28  # 空态提示行高


def grid_layout(count, image_widths=()):
    """算网格尺寸：返回 (面板宽, 面板高, 列宽, 列数, 行数)。纯函数，可离线单测。

    列宽取「最宽图标的点宽 + 2×内边距」，钳在 [CELL_W, CELL_MAX_W]：宽条不再被
    挤进正方形格子（无边框 NSButton 不执行 imageScaling，挤进去就是溢出/半截），
    窄图标也不跟着变宽；列数同时受 GRID_COLS 与「上限宽度装得下几列」约束；
    面板宽 = 2×EDGE + 实际列数的行宽，所以首格 x 恒等于 EDGE（探针据此验贴边）。
    """
    widths = [int(w) for w in (image_widths or ()) if w and w > 0]
    cell_w = CELL_W
    if widths:
        cell_w = max(CELL_W, min(CELL_MAX_W, max(widths) + 2 * CELL_PAD))
    if count <= 0:
        return EMPTY_W, EDGE * 2 + EMPTY_H, cell_w, 0, 1
    fit = max(1, int((PANEL_MAX_W - 2 * EDGE + CELL_GAP) // (cell_w + CELL_GAP)))
    cols = max(1, min(count, GRID_COLS, fit))
    rows = -(-count // cols)
    grid_w = cols * (cell_w + CELL_GAP) - CELL_GAP
    width = max(PANEL_MIN_W, min(PANEL_MAX_W, 2 * EDGE + grid_w))
    height = EDGE * 2 + rows * (CELL_H + CELL_GAP) - CELL_GAP
    return width, height, cell_w, cols, rows


HIDE_DELAY = 6  # 点按原生隐藏格后，临时显回的图标几秒后收回（菜单点击窗口）

# 正在走「显回→触发→收回」流程的 bid（跨线程只 add/discard，GIL 下安全）：
# sync_cc_now 的启动/周期同步必须避开这些——撞进显回窗口把它硬收回会重启
# MenuBarAgent 闪整条栏，还剥夺用户的菜单点击窗口（2026-11-24 闪断真凶之一）。
_inflight = set()
_live = []  # 活着的 RescuePanel 实例：不可控名单变化后据此重采，作废过期格子


def refresh_live_panels():
    """名单新落定时重采面板：过期格子里「其实就在栏上」的图标不该再当
    原生隐藏呈现——点它们会白闪一次菜单栏（自检落名单前的空窗期就是这样）。"""
    for p in list(_live):
        try:
            p.refresh_now()
        except Exception:  # noqa: BLE001 - 刷新失败不影响名单本身
            pass


def native_hidden_items(items, cfg):
    """构造「被原生通道藏起、此刻不在盘点里」的弹窗显示区伪项。

    配置为「弹窗显示」的图标被 isAllowed=false 藏掉后不进 AX 盘点
    （MenuBarAgent 不再暴露它），plan_sections 自然分不到桶；从配置键反推
    这些项补进面板（Thaw 同口径：面板只列看不见的，它们恰好全看不见）。
    图标位图截不到，格子走兜底链（按 bundle id 查 App 图标）。
    「永久隐藏」不补；PeaseBar 自己与 com.apple.* 永不触碰（is_protected）。
    """
    import types

    seen = {m.owner_bundle_id for m in items}
    # 去重只靠「此刻在栏上吗」(seen) 这道实况判据：真实项就在盘点里的不补
    # 伪项（QQ 案例的「栏上有、格子却标原生隐藏」鬼影靠 seen 就挡掉了）。
    # 不能再无条件减不可控名单：名单里若有项其实已被系统藏掉（不在栏上），
    # 减掉它就让它「既不在栏上、又进不了弹窗」两头消失（2026-11-24 报障：
    # OneDrive/ToDesk/Synology 全体不见）。配置要藏且确实不在栏上的，必须补
    # 回弹窗，用户才找得到、能显回。
    now_hidden = ccnative.hidden_bids_now() | set(ccnative.last_hidden())
    unmanaged = ccnative.unmanageable_set()
    out = []
    for key, sec in cfg["sections"].items():
        if sec != sections.SECTION_HIDDEN:
            continue
        bid, _, part = key.partition("|")
        if ccnative.is_protected(bid) or bid not in now_hidden:
            continue  # 受保护/App 没在跑：都不补
        # 不可控例外（2026-12-06 报障十三）：系统不托管的图标写了 false 也
        # 永远赖在栏上（WPS 云服务案例），原「在盘点里不补」让它们两头消失——
        # 栏上藏不掉、面板找不到，点击隐藏毫无反馈。补进格子带标注：用户
        # 至少能看见状态、能显回、能理解为什么藏不住。
        if bid in seen and bid not in unmanaged:
            continue  # 在盘点里且托管得住：面板旧逻辑管（栏上直接点）
        out.append(types.SimpleNamespace(
            label=part or bid, owner_app=bid.rsplit(".", 1)[-1],
            owner_bundle_id=bid, owner_pid=-1, key_part=part,
            stashed=False, notched=False, frame=None, el=None,
            is_stash_button=False, native_hidden=True,
            unmanageable=(bid in seen)))
    # 按配置 order 排：布局页拖完的顺序要立刻在面板生效（2026-11-25 用户反馈
    # 「顺序没变」的真根因——伪项原先按 sections 字典插入序输出，而拖动写的
    # 是 order 字段，两边永不相干）。order 里没有的键按原有插入序垫底。
    order = {k: i for i, k in enumerate(cfg.get("order") or [])}
    out.sort(key=lambda m: order.get(sections.item_key(m), len(order)))
    return out


def _app_running(bid):
    """App 此刻是否在跑（显回前的一票否决）：只查运行列表，不启进程。"""
    try:
        from AppKit import NSWorkspace
        return any((a.bundleIdentifier() or "") == bid
                   for a in NSWorkspace.sharedWorkspace().runningApplications())
    except Exception:  # noqa: BLE001 - 查不动就当在跑，宁可多试一次不可误拦
        return True


def try_reopen(bid, settle=1.6):
    """免显回捷径：reopen 事件（等价于再点一次 Dock 图标）唤起 App。

    成功判据两样，任一即算直达（都零鼠标、零写盘、零杀进程）：
    ① 冒出新窗口（Alcove/Snapzy 这类重开主窗）；
    ② App 被提到前台（QQ/微信这类已有窗口、reopen 只把它激活到最前）。
    报障十真机实测：QQ 已有主窗，`open -b com.tencent.qq` 0.4s 就把前台
    切到 QQ——旧版只数新窗口，把这条命中误判成落空又去走显回链，白闪两下
    还没开窗（用户「点千问/QQ 半天才出来、要回菜单栏」的根因）。
    配合 _reopen_learned 逐 App 学习：命中记 True（以后左键零闪秒开），
    落空记 False（不再白等，直接走显回链）。
    """
    import subprocess

    from AppKit import NSWorkspace
    ws = NSWorkspace.sharedWorkspace()
    app = next((a for a in ws.runningApplications()
                if (a.bundleIdentifier() or "") == bid), None)
    if app is None:
        return False
    pid = app.processIdentifier()
    base = trigger._snapshot()
    try:
        subprocess.run(["open", "-b", bid], capture_output=True)
    except Exception:  # noqa: BLE001 - open 调不动就当没反
        return False
    # 双判据轮询：新窗口 or 该 App 成前台，任一命中即零闪直达
    end = time.time() + settle
    while time.time() < end:
        if trigger._opened_since(base, pid):
            return True
        front = ws.frontmostApplication()
        if front is not None and front.processIdentifier() == pid:
            return True
        time.sleep(trigger.POLL)
    return False


# bid → 左键能否用 reopen 直达（未试过的不在表里，首试后必有 True/False）
_reopen_learned = {}
# 右键试过但弹不出菜单的 bid（QQ/钉钉那一家无可操作 AX 元素、合成右键又已停用）：
# 记下来后右键直接如实告知，不再白走一遍显回→收回（报障十「白闪两下没反应」）
_menu_unsupported = set()


def open_native_hidden_async(bid, on_done=None, prefer_menu=False):
    """点「原生隐藏」格子：先守门，真被藏着的才走显回→触发→收回。

    prefer_menu=True（右键）透传给两处 trigger.open_item：弹菜单语义优先；
    右键不走 reopen 捷径——reopen 开的是主窗口（左键语义），弹不了状态菜单。

    为什么需要守门（2026-11-24 用户报障「点格子闪两下、图标还不回去」）：
    显回/收回各重启一次 MenuBarAgent = 两次闪断，而下面两种情形根不用闪：
    ① 图标此刻就画在栏上（不可控名单、或面板快照过期）——直接触发真项；
      给这类 App 写 isAllowed=false 根无效（系统不托管），收回永远收不成，
      用户看到的就是「图标始终在栏上没回去」；
    ② App 没在跑——显回也变不出图标（实测空等 8s），如实告知即可。
    只有真被藏着的（③）才值得付一次显回闪断——而闪断还能免：左键先试
    reopen 直达（③前，命中则零闪零等待窗口即开窗）。
    """
    if bid in _inflight:
        # 连点防重入（报障九「点了半天」诱因之一）：上一发还在显回/触发中，
        # 叠第二条链只会互相翻转 isAllowed、多付闪断——开线程前就拦下
        print(f"[PeaseBar] {bid} 上一发唤起还在进行中，本次不叠加")
        if on_done is not None:
            on_done("上一发唤起还在进行中（已在等图标回栏），本次点击不叠加", False)
        return
    if prefer_menu and bid in _menu_unsupported:
        # 已学到：这个 App 的原生状态菜单只认菜单栏上的真实右键，弹窗内
        # 触发要么无 AX 元素、要么合成右键已停用——再走显回链只会白闪两下还
        # 弹不出菜单（报障十 QQ 右键）。如实告知，零闪。
        if on_done is not None:
            on_done("这个 App 的原生菜单只能在菜单栏上直接右键触发（弹窗内不控制"
                    "鼠标做不到），已免去一次白闪", False)
        return

    def run():
        online = next((m for m in inventory.list_items()[0]
                       if m.owner_bundle_id == bid and not m.is_stash_button),
                      None)
        if online is not None:
            # ① 就在栏上：不碰 plist、不重启 Agent，直接 AX 触发（零闪断）
            try:
                how, seen = trigger.open_item(online, prefer_menu=prefer_menu)
                how = f"图标本来就在菜单栏上，直接触发：{how}"
            except Exception as exc:  # noqa: BLE001
                how, seen = f"直接触发异常（{exc}）", False
            if on_done is not None:
                on_done(how, seen)
            return
        if not _app_running(bid):
            # ② App 没在跑：报障十一——左键就该把 App 拉起来（用户「点未
            # 启用的图标没反应」的预期就是点开它）。open -b 启动零写盘零
            # 杀 Agent；启动后若它新注册的状态项泄回栏上，由周期核对
            # （sync_cc_now soft 漏网分支）去抖收回。右键（弹菜单）没跑就
            # 无从弹，如实告知。
            if prefer_menu:
                if on_done is not None:
                    on_done("App 没在跑（没图标可显回，已免去一次菜单栏重启）", False)
                return
            import subprocess
            try:
                subprocess.run(["open", "-b", bid], capture_output=True)
                how, seen = "App 本没在跑，已为你启动", True
            except Exception as exc:  # noqa: BLE001
                how, seen = f"App 本没在跑，启动失败（{exc}）", False
            if on_done is not None:
                on_done(how, seen)
            return
        # ③ 真被原生通道藏着的：左键先试 reopen 直达（逐 App 学习，命中即
        # 零闪秒开），落空或未学过的右键才走显回→触发→收回
        if not prefer_menu and _reopen_learned.get(bid, False):
            if try_reopen(bid):
                if on_done is not None:
                    on_done("reopen 直达：没动菜单栏，窗口直接开了", True)
                return
            _reopen_learned[bid] = False  # 不认 reopen 的 App 不再白试（一次为限）
        elif not prefer_menu and bid not in _reopen_learned:
            if try_reopen(bid):
                _reopen_learned[bid] = True
                if on_done is not None:
                    on_done("reopen 直达（首试命中，已记住这条路）：零闪断", True)
                return
            _reopen_learned[bid] = False
        _inflight.add(bid)
        try:
            ccnative.set_apps_allowed([bid], True)
            item = None
            # 等待窗口要盖住「显回被去抖顺延」的情形（报障七：连杀撞 launchd
            # 节流，apply_now 改为窗口内顺延）：图标会到顺延重画后才出现。
            # 报障九提速：不再先 sleep 1.2 再慢轮——Agent 重启典型只 ~0.3s，
            # 直接 0.15s 步进轮询，图标一出现在盘点就走，常态命中从 ~1.5s 压到 <1s
            end = time.time() + 8.0 + ccnative.HARD_APPLY_MIN_GAP
            # 报障十一回归修复：报障九只等「图标出现在盘点里」就取项，但 Agent
            # 刚重启那一瞬 App 的状态项虽已注册、可操作的 AX 元素（el）还没建好
            # ——拿 el=None 的项去 open_item 会直落「合成右键已停用」（QQ 那一家
            # 之外的 ToDesk/Qoder 本来 AXPress/AXShowMenu 能弹菜单，也被误判成
            # 弹不出，还错进 _menu_unsupported，之后右键全走无声直通=用户「右键
            # 完全没反应」）。改为等 el 就绪再走；封顶 4s（QQ/钉钉那一家永远不给
            # el，到点就按硬边界处理，不死等）。
            el_ready_by = time.time() + 4.0
            while time.time() < end:
                for m in inventory.list_items()[0]:
                    if m.owner_bundle_id == bid and not m.is_stash_button:
                        item = m
                        break
                if item is not None and (item.el is not None
                                         or time.time() >= el_ready_by):
                    break
                time.sleep(0.15)
            if item is not None and item.el is None:
                # 到封顶仍没等到可操作元素（QQ 家族硬边界）：再稳一下坐标类触发
                # 也无从下手，交给下面 open_item 如实落回「无 AX 元素」分支
                time.sleep(0.6)
            if item is None:
                # 显回没出来：盘上改回 false 即可（栏上本来就没它），
                # 不兜底重画——白闪一次没有任何收益
                ccnative.set_apps_allowed([bid], False, hard=False)
                if on_done is not None:
                    on_done("显回菜单栏后没等到它的图标（App 可能没在跑）", False)
                return
            result = trigger.open_item(item, prefer_menu=prefer_menu)
            if not result[1]:
                # 首投落空自动补投一次：刚重连的 App 处理程序可能还没就绪
                # （报障八 Qoder 案例：回执正常但没开窗），隔 0.8s 再试
                time.sleep(0.8)
                result = trigger.open_item(item, prefer_menu=prefer_menu)
            if prefer_menu and not result[1]:
                # 右键弹了两次都没弹出菜单：记下这个 bid，下次右键直接告知、
                # 不再白走显回→收回（报障十 QQ/钉钉那一家无可操作 AX元素）
                _menu_unsupported.add(bid)
            time.sleep(HIDE_DELAY)  # 菜单还开着就继续点，到点收回
            # 收回走硬 apply，但距显回只隔 HIDE_DELAY，必撞去抖窗口→自动顺延
            # 到窗口尾一次生效：图标多赖几秒但整栏零死屏；旧版此处直杀吃
            # launchd 节流 9s，就是报障七「点弹窗图标后菜单栏没十几秒」主因
            ccnative.set_apps_allowed([bid], False)
            if on_done is not None:
                on_done(*result)
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            try:
                # 异常也别把图标长期留在栏上：硬收回，当场回去
                ccnative.set_apps_allowed([bid], False)
            except Exception:  # noqa: BLE001
                pass
        finally:
            # 收回已落盘（软/硬都写了 false）才摘牌子；中途 return 的分支也走这里
            _inflight.discard(bid)

    threading.Thread(target=run, daemon=True).start()


class KeyPanel(NSPanel):
    """允许成为 key 的无边框面板（否则收不到失焦事件）。"""

    def canBecomeKey(self):
        return True


class _CellButton(NSButton):
    """面板格子：裸 NSButton 只在左键 mouseUp 发 action，右键点了无声
    （2026-11-25 报障「弹窗里右键图标没反应」的根因）。这里把右键接住
    转成 onIconRightClick:（弹菜单语义）；不调 super——否则 NSView 会沿
    响应链找上下文菜单，把事件吞在系统菜单路径上。"""

    def rightMouseDown_(self, event):
        target = self.target()
        if target is not None:
            target.onIconRightClick_(self)


class RescuePanel(NSObject):
    """救援面板控制器：持有 NSPanel，负责构建网格、弹出与收回。"""

    def initWithAnchor_(self, anchor_provider):
        """anchor_provider：返回控制图标按钮的屏幕坐标 AppKit frame (x, y, w, h)。"""
        # PyObjC 13.0：super().init()/super(C, self).init() 均抛 AttributeError，必须用 objc.super
        self = objc.super(RescuePanel, self).init()
        if self is None:
            return None
        self.anchor_provider = anchor_provider
        _live.append(self)  # 供 refresh_live_panels 找到这个实例
        self.items = []
        self.panel = None
        self._monitor = None  # 全局鼠标按下监听（失焦收回，不依赖 key 状态）
        self._timeout_timer = None  # 超时自动收回（F5）
        self._snapshot = None    # 上一次采集的数据快照：无它也能秒开渲染
        self._collecting = False  # 后台采集进行中标记（防重入）
        self._pending = None      # 后台采完待回主线程的结果
        return self

    # ---------- 对外接口 ----------

    def toggle(self):
        """左键入口：面板开着就关，关着就开。"""
        if self.panel is not None and self.panel.isVisible():
            print("[PeaseBar] toggle: 面板开着 → 关闭")
            self.close()
        else:
            print("[PeaseBar] toggle: 面板关着 → 打开")
            self.show()

    def show(self):
        """秒开：先用快照渲染显示，再后台采集刷新（T98：点击响应与重活解耦）。"""
        t0 = time.perf_counter()
        print("[PeaseBar] 面板 show 开始")
        try:
            if self._snapshot is None:
                # 首次无快照（prewarm 还没采完）：只能同步采一次，仅此一回
                self._snapshot = self._collect()
            self._render(self._snapshot)
            print(f"[PeaseBar] 网格完成（{time.perf_counter() - t0:.3f}s），"
                  f"frame={self.panel.frame()}")
            self.panel.makeKeyAndOrderFront_(None)
            NSApp.activateIgnoringOtherApps_(True)
            # 失焦收回（F5）：合成事件场景 App 激活是半吊子状态（isActive=False，
            # key 永远 False），resignKey 路线不可靠；改用全局鼠标按下监听：
            # 点击面板外即收回。本 app 自身的事件（状态图标 toggle、面板内点击）
            # 不会进 global monitor，由各自逻辑处理，互不干扰
            if self._monitor is None:
                self._monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                    NSEventMaskLeftMouseDown, self._outsideClick_)
            self._arm_timeout()  # 超时自动收回（F5）
            self._start_background_refresh()  # 显示后再换最新数据，不阻塞点击响应
            print(f"[PeaseBar] 面板已显示：visible={self.panel.isVisible()}，"
                  f"key={self.panel.isKeyWindow()}，active={NSApp.isActive()}")
        except Exception:
            import traceback
            traceback.print_exc()

    def close(self):
        print("[PeaseBar] close 调用")
        self._disarm_timeout()
        if self._monitor is not None:
            NSEvent.removeMonitor_(self._monitor)
            self._monitor = None
        if self.panel is not None:
            self.panel.orderOut_(None)

    # ---------- 内部：面板与网格 ----------

    def _ensure_panel(self, size):
        """懒创建面板（尺寸随内容变化，size = (宽, 高)）。"""
        width, height = size
        if self.panel is None:
            panel = KeyPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(0, 0, width, height),
                NSWindowStyleMaskBorderless,
                2,  # backing buffered
                False,
            )
            panel.setLevel_(25)  # 与菜单栏同层（statusBar level），弹在其下方
            # NSPanel 的 hidesOnDeactivate 默认 YES：App 失活时系统会把面板藏起，
            # 但不翻转 isVisible()、不触发 resignKey，使 toggle 状态机错乱。
            # 关掉它，失焦收回完全交给 windowDidResignKey（F5）
            panel.setHidesOnDeactivate_(False)
            panel.setOpaque_(False)
            panel.setBackgroundColor_(NSColor.clearColor())
            panel.setHasShadow_(True)
            panel.setReleasedWhenClosed_(False)
            # 探针靠这个认面板（宽度现在随内容变，不能再拿 468 当指纹）
            panel.setAccessibilityIdentifier_("peasebar-panel")
            panel.setDelegate_(self)
            self.panel = panel
        else:
            # 复用已存在的面板（NSWindow 没有 setFrame: 选择子，只有 setFrame:display:，
            # PyObjC 对应 setFrame_display_；直接调 setFrame_ 会 AttributeError）
            f = self.panel.frame()
            self.panel.setFrame_display_(
                NSMakeRect(f.origin.x, f.origin.y, width, height), True)
        return self.panel

    # ---------- 内部：采集（重活，可后台）与渲染（主线程） ----------
    
    def prewarm(self):
        """启动后后台预热快照：第一次点击也能秒开。"""
        self._start_background_refresh()
    
    def refresh_now(self):
        """设置变更/展开收纳后：作废位图缓存并后台刷新（面板开着就即时更新）。"""
        capture.invalidate_cache()
        if self._snapshot is None:
            self._snapshot = self._collect()
            if self.panel is not None and self.panel.isVisible():
                self._render(self._snapshot)
        else:
            self._start_background_refresh()
    
    def _collect(self):
        """纯数据采集：盘点 → 挑「被隐藏的图标」→ 位图。不做任何 AppKit UI，可子线程调用。
    
        照 Thaw：弹窗不是全量镜像——菜单栏此刻画着的图标不出现在面板里；
        面板只负责找回「看不见」的：配置隐藏、被原生通道（isAllowed=false）
        藏掉不在盘点里的 + 配置隐藏但被系统收纳/刘海挡住的 + 可见区被系统
        收纳/刘海遮挡的。仍画在栏上的不列（栏上直接点就行，不重复）；永久隐藏不展示。
        """
        all_items, _ = inventory.list_items()
        items = [m for m in all_items if not m.is_stash_button]
        cfg = sections.load_config()
        # force_visible 按实况门控：只把「不可控名单 ∩ 此刻真在栏上」的归
        # 可见区；已被藏掉（不在栏上）的那批不强行拉到可见区，否则它们既不
        # 在栏上、又进不了弹窗（native_extra 靠 seen 去重），两头消失
        buckets = sections.plan_sections(
            items, cfg, ccnative.unmanageable_visible(m.owner_bundle_id for m in items))
        # 面板只列「此刻看不见」的（docstring 承诺的真实现）：配置隐藏但被挤出、
        # 仍画在菜单栏上的不列——它在栏上直接点就行，再列一份会造成
        # 「面板也有、菜单栏也有」的重复困惑（用户真机实测反馈）。
        hidden_group = [m for m in buckets[sections.SECTION_HIDDEN]
                        if getattr(m, "stashed", False)
                        or getattr(m, "notched", False)]
        # 可见区里此刻没画在菜单栏上的（被收纳/被刘海挡）：救援目标
        lost_group = [m for m in buckets[sections.SECTION_VISIBLE]
                      if m.stashed or m.notched]
        # 原生通道（isAllowed=false）藏起的图标不在盘点里，从配置反推补格子
        native_extra = native_hidden_items(items, cfg)
        stashed = sum(1 for m in items if m.stashed)
        notched = sum(1 for m in items if m.notched)
        # 单张网格：用户藏的（原生隐藏 + 系统收纳/刘海）→ 系统藏的（区分进 tooltip）
        group = hidden_group + native_extra + lost_group
        # 伪项也要进 items：格子 tag 是 items 下标（onIconClick_ 按索引取）
        items = list(items) + native_extra
        # 图标位图（只显示图标）：截不到像素时 capture_icons 会用兜底图标顶上；
        # 位置没变时代际缓存命中，后台刷新也不会重截
        images, no_perm = capture.capture_icons(items)
        print(f"[PeaseBar] 盘点完成：总 {len(all_items)} 项，弹窗显示 {len(hidden_group)} 项，"
              f"原生隐藏 {len(native_extra)} 项，被收纳 {stashed} 项，刘海 {notched} 项；"
              f"网格 {len(group)} 项"
              + ("，无屏幕录制权限→兜底图标" if no_perm else ""))
        return {"items": items, "images": images, "group": group}
    
    def _start_background_refresh(self):
        """后台采集（防重入）：同一时刻最多一份，点击再快也不会排队堆积压垮主线程。"""
        if self._collecting:
            return
        self._collecting = True
        threading.Thread(target=self._collect_worker, daemon=True).start()
    
    def _collect_worker(self):
        """子线程：只采纯数据，采完回主线程渲染（UI 绝不在子线程碰）。"""
        try:
            self._pending = self._collect()
        except Exception:
            import traceback
            traceback.print_exc()
            self._pending = None
        self.performSelectorOnMainThread_withObject_waitUntilDone_(
            "_refreshDone:", None, False)
    
    def _refreshDone_(self, _sender):
        """主线程回调：快照落袋；面板还开着就地更新（不抢焦点、不重设超时）。"""
        self._collecting = False
        snap = self._pending
        self._pending = None
        if snap is None:
            return
        self._snapshot = snap
        if self.panel is not None and self.panel.isVisible():
            self._render(snap)
    
    @objc.python_method
    def _render(self, snap):
        """主线程渲染单张干净网格：无标题、无按钮、图标居中（Thaw 式）。

        必须 @objc.python_method：单参且无尾下划线的名字会被 PyObjC 拿去对号
        运行时里已存在的 0 参选择子 _render，建类即 BadPrototypeError（T41 变体，
        启动装配崩、面板快捷键全挂——日志里抓到的真因）。"""
        items, images, group = snap["items"], snap["images"], snap["group"]
        self.items = items  # onIconClick_ 按 tag 取格，必须与快照一致
        # 先把每格的图定下来：列宽要按最宽的那张图算，不能先定尺寸再塞图
        cell_imgs = []
        for item in group:
            img = images.get(sections.item_key(item))
            if img is None:
                img = capture.fallback_image_for_item(item)
            cell_imgs.append(img)
        width, height, cell_w, cols, _rows = grid_layout(
            len(group), [i.size().width if i is not None else 0 for i in cell_imgs])
        panel = self._ensure_panel((width, height))
    
        # 内容视图：毛玻璃背景 + 手动布局
        content = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))
        blur = NSVisualEffectView.alloc().initWithFrame_(content.frame())
        blur.setMaterial_(NSVisualEffectMaterialPopover)
        blur.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
        blur.setState_(1)  # active
        blur.setWantsLayer_(True)
        blur.layer().setCornerRadius_(12)
        content.addSubview_(blur)
    
        if not group:
            empty = NSTextField.labelWithString_(tr("panel.empty"))
            empty.setFont_(NSFont.systemFontOfSize_(11))
            empty.setTextColor_(NSColor.secondaryLabelColor())
            empty.setAlignment_(1)  # 居中
            empty.setFrame_(NSMakeRect(EDGE, EDGE + (EMPTY_H - 16) // 2,
                                       width - 2 * EDGE, 16))
            content.addSubview_(empty)
        else:
            # 面板宽就是「行宽 + 2×EDGE」，所以 x0 恒等于 EDGE（真窄到装不下才居中）
            grid_w = cols * (cell_w + CELL_GAP) - CELL_GAP
            x0 = (width - grid_w) / 2
            # 格子 tag 必须是全量 items 的下标（onIconClick_ 按 tag 取 self.items），
            # 网格是展示顺序，用 id 映射还原原索引
            id_to_idx = {id(m): i for i, m in enumerate(items)}
            top = height - EDGE
            for idx, (item, img) in enumerate(zip(group, cell_imgs)):
                row, col = divmod(idx, cols)
                x = x0 + col * (cell_w + CELL_GAP)
                y = top - CELL_H - row * (CELL_H + CELL_GAP)
                content.addSubview_(
                    self._make_cell(item, id_to_idx[id(item)], img, x, y, cell_w))
    
        panel.setContentView_(content)
        self._position_panel((width, height))

    def _make_cell(self, item, index, image, x, y, w=CELL_W):
        """网格格子：**只有图标**（无位图时兜底图标顶上），名字只进悬停提示。"""
        btn = _CellButton.alloc().initWithFrame_(NSMakeRect(x, y, w, CELL_H))
        img = image if image is not None else capture.fallback_image_for_item(item)
        # 同比例缩一份副本收进格子：宽条（网速/温度）不溢出压邻居，也不半截
        img = capture.scaled_copy(img, w - 2 * CELL_PAD, CELL_H - 2 * CELL_PAD)
        if img is not None:
            btn.setImage_(img)
        btn.setTitle_("")
        # 只有图、居中：原先写的 5 其实是 NSImageAbove（图在标题上方），
        # 空标题下图标被顶到格子上沿；NSImageOnly=1 才居中（t72 像素定位实测）
        btn.setImagePosition_(NSImageOnly)
        # 宽图标（网速/温度这类文字条）的宽度收口在 capture.fit_box：
        # 无边框 NSButton 不执行 imageScaling，这里只当兜底（值为 ProportionallyDown，
        # 写成 3 就变成 UpOrDown、会把小图撑满）
        btn.setImageScaling_(NSImageScaleProportionallyDown)
        # 不画按钮外形：rounded 胶囊会在图标后面垫一块灰底，违背「只显示图标」
        # （P42 截图实测：带 bezel 时格子四角与背景差 54，去掉后只剩毛玻璃本身）
        btn.setBordered_(False)
        btn.setTag_(index)     # 必须是全量 items 下标（onIconClick_ 按 tag 取）
        btn.setTarget_(self)
        btn.setAction_("onIconClick:")
        owner = tr("common.system") if item.owner_app == "系统" else item.owner_app
        tip = tr("panel.tip.base", label=item.label, owner=owner, bid=item.owner_bundle_id)
        if item.stashed:
            tip += tr("panel.tip.stashed")
        if item.notched:
            tip += tr("panel.tip.notched")
        if getattr(item, "native_hidden", False):
            tip += tr("panel.tip.native")
        if getattr(item, "unmanageable", False):
            tip += tr("panel.tip.unmanageable")
        btn.setToolTip_(tip)
        btn.setAccessibilityLabel_(item.label)
        # 身份标识用配置键（与设置窗口同一套）：图标名是活文本，不能当身份用
        btn.setAccessibilityIdentifier_(sections.item_key(item))
        return btn

    def _position_panel(self, size):
        """面板定位：控制图标 AppKit frame，水平居中锚定在图标正下方 4pt。"""
        width, height = size
        anchor = self.anchor_provider() if self.anchor_provider else None
        print(f"[PeaseBar] 面板定位：anchor={anchor}，size={size}")
        screen = NSScreen.mainScreen()
        if anchor is None or screen is None:
            self.panel.center()
            return
        ax, ay, aw, ah = anchor  # AppKit 屏幕坐标（左下原点）；菜单栏在屏幕顶部，ay 即按钮底边/菜单栏下缘
        x = ax + aw / 2 - width / 2
        sframe = screen.frame()
        x = max(sframe.origin.x + 8,
                min(x, sframe.origin.x + sframe.size.width - width - 8))
        y = ay - height - 4  # 面板顶边贴按钮底边下方 4pt（AppKit y 向上，origin 是左下角）
        self.panel.setFrameOrigin_(NSMakePoint(x, y))

    # ---------- 动作 ----------

    def onIconClick_(self, sender):
        """单击面板内图标：触发真实图标（左键语义），面板随即收起。"""
        self._trigger_cell(sender, prefer_menu=False)

    def onIconRightClick_(self, sender):
        """右键面板内图标：同一链路，但弹菜单语义优先（2026-11-25 报障）。

        零鼠标红线下的边界：极少数 App（QQ/钉钉那一家部分）的原生菜单只答
        合成右键，光标不能动，它们右键落回 AXPress、与左键同效——
        至少面板会收、图标会响应，不再无声无息。
        """
        self._trigger_cell(sender, prefer_menu=True)

    @objc.python_method
    def _trigger_cell(self, sender, prefer_menu):
        """左/右键格子的共同链路：先收面板，再丢后台触发真实图标。

        触发走 trigger 的阶梯（T61/T66：AXPress → AXShowMenu，右键时 AXShowMenu
        提到最前），并且丢后台跑：阶梯里全是跨进程等待（最坏 ~3s），卡在主线程
        会把面板和热键一起冻住。
        面板先收再触发：对方的菜单跟踪循环会占住主线程，面板不先收掉会一直悬在那儿。

        为什么不能只靠坐标：合成点击按 App 家族分裂（部分根本不吃），而被收纳的图标
        frame 不是画出来的位置（坐标点击 0/9），那一类只能靠 AXPress 投递。
        """
        idx = sender.tag()
        item = self.items[idx] if 0 <= idx < len(self.items) else None
        self.close()  # 先收面板：对方的菜单跟踪循环会占住主线程
        if item is None:
            return

        if getattr(item, "native_hidden", False):
            # 原生隐藏格：图标不在 AX 树里，直接投不了，走显回→触发→收回复合链路
            def done_native(how, seen):
                print(f"[PeaseBar] 触发 {item.owner_app}/{item.label}"
                      f"（原生隐藏）：{how}，反应={'有' if seen else '无'}")

            open_native_hidden_async(item.owner_bundle_id, done_native,
                                     prefer_menu=prefer_menu)
            return

        def done(how, seen):
            # 子线程回调：只写日志，不碰 UI
            print(f"[PeaseBar] 触发 {item.owner_app}/{item.label}"
                  f"{'（被收纳）' if item.stashed else ''}：{how}，反应={'有' if seen else '无'}")

        trigger.open_item_async(item, done, prefer_menu=prefer_menu)

    def toggle_stash(self):
        """展开/收起系统收纳区（F12，已移到控制图标右键菜单，面板本体不留按钮）：
        操作后作废位图缓存并刷新，面板开着就即时更新。"""
        inventory.set_stash_revealed(not inventory.stash_revealed())
        self.refresh_now()

    # ---------- 超时自动收回（F5） ----------

    def _arm_timeout(self):
        """按 config.json 的 panel_timeout（秒）设定超时收回；0/负值 = 不超时。"""
        self._disarm_timeout()
        timeout = sections.load_config().get("panel_timeout", 8)
        if not timeout or timeout <= 0:
            print("[PeaseBar] 超时收回：已禁用（panel_timeout=0）")
            return
        self._timeout_timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            float(timeout), self, "onTimeout:", None, False)
        NSRunLoop.mainRunLoop().addTimer_forMode_(self._timeout_timer, NSRunLoopCommonModes)
        print(f"[PeaseBar] 超时收回：{timeout:.0f}s 后自动关面板")

    def _disarm_timeout(self):
        """撤销超时计时器（幂等）。"""
        t = self._timeout_timer
        if t is not None and t.isValid():
            t.invalidate()
        self._timeout_timer = None

    def onTimeout_(self, timer):
        """超时到期：面板还开着则收回。"""
        print("[PeaseBar] 面板超时 → 自动收回")
        self._disarm_timeout()
        self.close()

    # ---------- 失焦收回（F5） ----------

    def _outsideClick_(self, event):
        """全局监听回调：面板外左键按下 → 收回。NSEvent.mouseLocation 是屏幕
        AppKit 坐标（左下原点），与 panel.frame() 同坐标系可直接比较。"""
        if self.panel is None or not self.panel.isVisible():
            return
        loc = NSEvent.mouseLocation()
        f = self.panel.frame()
        if (f.origin.x <= loc.x <= f.origin.x + f.size.width
                and f.origin.y <= loc.y <= f.origin.y + f.size.height):
            return  # 面板内点击：交给面板自身控件
        # 控制图标点击：交给 toggle 处理。实测 App 未激活时 global monitor
        # 也会收到状态图标的点击（它不在「本 app 事件」流里），不忽略会与
        # toggle 双火（刚开就被收回，状态机错乱）
        if self.anchor_provider is not None:
            anchor = self.anchor_provider()
            if anchor is not None:
                ax, ay, aw, ah = anchor
                if (ax - 2 <= loc.x <= ax + aw + 2
                        and ay - 2 <= loc.y <= ay + ah + 2):
                    return
        print(f"[PeaseBar] 全局监听：面板外点击 ({loc.x:.0f},{loc.y:.0f}) → 收回")
        self.close()

    def windowDidResignKey_(self, notification):
        print("[PeaseBar] windowDidResignKey → 收回面板")
        self.close()
