#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ControlCenter 按 App 显隐通道（macOS 27「系统设置 > 菜单栏」的存储直写）。

隐藏机制的真相（真机实证 2026-11-23，Thaw native 模式同源）：
- `~/Library/Group Containers/group.com.apple.controlcenter/.../group.com.apple.controlcenter.plist`
  里的 `trackedApplications[]` 每条记录带 `isAllowed`（该 App 菜单栏图标是否允许显示）；
- 外部写 `isAllowed=false` 后 **killall MenuBarAgent**（渲染宿主重读）→ 图标从菜单栏
  消失而 App 进程照常运行；`isAllowed=true` 同法 → 图标回来。双向可逆；
- **不受系统收纳条容量限制**（这是系统级开关，不是溢出区），因此「想藏几枚藏几枚」；
- 图标隐藏后从 AX 树消失，点击弹窗格子需「先临时显示 → AXPress 弹菜单 → 再收回」。

为何不 killing ControlCenter：只杀 cfprefsd（清偏好缓存）+ MenuBarAgent（渲染宿主）
即可生效；ControlCenter 不参与判定。为何外部写 plist 是安全的：写完立即 killall
cfprefsd，launchd 拉起新实例从磁盘重读，旧缓存不会回写覆盖。
"""
import os
import plistlib
import subprocess
import threading
import time

from peasebar import sections

# 记录文件路径（TCC 只保护目录列举，按完整路径读写不受限——实证可读写）
CC_PLIST = os.path.expanduser(
    "~/Library/Group Containers/group.com.apple.controlcenter/"
    "Library/Preferences/group.com.apple.controlcenter.plist")

# 永不允许隐藏的 bundle id：PeaseBar 自己的控制图标必须常显，否则面板叫不出来
PROTECTED = {"com.pease.peasebar"}


def is_protected(bid):
    """true = 这个 bundle id 不适用本通道：PeaseBar 自己，或 Apple 自家（含 agent）。"""
    if not bid:
        return True
    return bid in PROTECTED or bid.startswith("com.apple.")


# 侧车状态文件：记下 PeaseBar 上轮藏了谁（与用户手动在系统设置里关的区分开，
# 启动同步只翻转自己藏过的，不动用户的手动选择）
def state_path():
    return sections.config_path() + ".cc"


def record_hidden(bids):
    """把本轮 PeaseBar 藏的 bundle id 落盘（去重保序）。

    幂等短路：目标集与盘上已一致就不重写文件——否则 60s tick 每分钟
    都摸一次 mtime，监控/备份会被假变更刷屏（体检 S1-2 残留）。"""
    import json
    try:
        with open(state_path(), "r", encoding="utf-8") as f:
            prev = json.load(f)
    except Exception:
        prev = []
    merged = [b for b in prev if b not in bids] + sorted(bids)
    if merged == prev:
        return merged
    try:
        with open(state_path(), "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False)
    except Exception:
        pass
    return merged


def last_hidden():
    """上轮 PeaseBar 藏的 bundle id 列表（无记录返回空表）。"""
    import json
    try:
        with open(state_path(), "r", encoding="utf-8") as f:
            return [b for b in json.load(f) if not is_protected(b)]
    except Exception:
        return []


def is_writable():
    """记录文件可读可写则通道可用（系统升级可能变动，失败时上层回退拖拽）。"""
    try:
        with open(CC_PLIST, "rb") as f:
            plistlib.load(f)
        return os.access(CC_PLIST, os.W_OK)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 不可控名单：写入 isAllowed=false 并 apply 后图标仍在线的 bid——系统不托管
# 这类 App 的状态项显隐（它们不走 trackedApplications 开关）。记入名单后
# 自检/周期核对不再对其重试，彻底消灭「每分钟闪断」循环。
# 出名单机制是 TTL 而不是启动清空（2026-11-24 报障「每次启动先没一下」）：
# 启动清名单会让同步链路对这些 bid 重新写 false、有实效差异就硬 apply
# 重启 MenuBarAgent——每次开机白闪一次，「重试一次」的代价整周期化。
# 现在条目带记入时间戳，满 UNMANAGEABLE_TTL 天才随读盘自动出名单重试一次
# （系统行为可能随版本/登录态变化，靠 TTL 兜住重试机会）。
# ---------------------------------------------------------------------------
UNMANAGEABLE_TTL = 7 * 86400  # 名单条目有效期：7 天后自动出名单重试一次
_unmanageable = set()  # 进程内缓存
_unmanageable_ts = {}  # bid -> 记入时刻（落盘用，过期判定依据）
_unmanageable_loaded = False


def _unmanageable_path():
    return sections.config_path() + ".cc_unmanageable"


def load_unmanageable():
    """懒加载：从磁盘读入不可控名单，过期条目随读盘淘汰（即自动重试窗口）。"""
    global _unmanageable, _unmanageable_ts, _unmanageable_loaded
    import json
    import time
    _unmanageable_loaded = True
    _unmanageable, _unmanageable_ts = set(), {}
    try:
        with open(_unmanageable_path(), "r", encoding="utf-8") as f:
            raw = json.load(f)
        now = time.time()
        if isinstance(raw, dict):  # 新格式 {bid: 记入时刻}
            kept, expired = {}, []
            for b, ts in raw.items():
                if isinstance(ts, (int, float)) and now - ts < UNMANAGEABLE_TTL:
                    kept[b] = ts
                else:
                    expired.append(b)
            _unmanageable_ts = kept
            _unmanageable = set(kept)
            if expired:
                print(f"[PeaseBar] CC 不可控名单到期出名单 {len(expired)} 项"
                      f"（满 {UNMANAGEABLE_TTL // 86400} 天，重试探测）："
                      f"{', '.join(sorted(expired)[:5])}")
        else:  # 旧格式 bid 数组：兼容读入，统一按当前时刻续期
            _unmanageable = {b for b in raw if isinstance(b, str)}
            _unmanageable_ts = {b: now for b in _unmanageable}
    except Exception:
        _unmanageable = set()


def is_unmanageable(bid):
    """bid 是否已确认「系统不托管其显隐」——自检/周期据此免检免重试。"""
    if not _unmanageable_loaded:
        load_unmanageable()
    return bid in _unmanageable


def mark_unmanageable(bids):
    """把写后仍在线的 bid 加入不可控名单并落盘（带时间戳，TTL 后自动出名单）。"""
    global _unmanageable, _unmanageable_ts
    if not _unmanageable_loaded:
        load_unmanageable()
    new = {b for b in bids if b not in _unmanageable and not is_protected(b)}
    if not new:
        return
    import time
    _unmanageable |= new
    _unmanageable_ts.update({b: time.time() for b in new})
    import json
    try:
        with open(_unmanageable_path(), "w", encoding="utf-8") as f:
            json.dump(_unmanageable_ts, f, ensure_ascii=False)
    except Exception:
        pass
    print(f"[PeaseBar] CC 不可控名单新增 {len(new)} 项（系统不托管其显隐，"
          f"后续不再重试）：{', '.join(sorted(new)[:5])}")


def unmanageable_set():
    """当前不可控名单快照（调用方据此过滤）。"""
    if not _unmanageable_loaded:
        load_unmanageable()
    return set(_unmanageable)


def unmanageable_visible(online_bids):
    """「不可控名单 ∩ 此刻真的画在栏上的 bid」——这才是该按栏上实况
    强制归可见区（force_visible）的那批。不可控的本义就是「写了 isAllowed=
    false 系统也不肯藏、它仍在栏上」；一旦某个 bid 其实已被藏起来（不在栏上），
    它就不再是「不可控」，不该再被 force_visible 拉到可见区，否则
    「弹窗伪项 + 可见区」都拿不到它，图标两头消失（2026-11-24 报障：
    OneDrive/ToDesk/Synology 既不在栏上又进不了弹窗）。"""
    return unmanageable_set() & set(online_bids)


def unmark_unmanageable(bids):
    """把其实已被成功隐藏的 bid 移出不可控名单并落盘（名单反证修正）。"""
    global _unmanageable, _unmanageable_ts
    if not _unmanageable_loaded:
        load_unmanageable()
    gone = {b for b in bids if b in _unmanageable}
    if not gone:
        return
    _unmanageable -= gone
    for b in gone:
        _unmanageable_ts.pop(b, None)
    import json
    try:
        with open(_unmanageable_path(), "w", encoding="utf-8") as f:
            json.dump(_unmanageable_ts, f, ensure_ascii=False)
    except Exception:
        pass
    print(f"[PeaseBar] CC 不可控名单移除 {len(gone)} 项（系统其实托管得住、"
          f"已被成功隐藏，重新纳入周期核对）：{', '.join(sorted(gone)[:5])}")


def clear_unmanageable():
    """清空名单（仅测试/排障用——启动链路不再调用，出名单靠 TTL）。"""
    global _unmanageable, _unmanageable_ts, _unmanageable_loaded
    _unmanageable = set()
    _unmanageable_ts = {}
    _unmanageable_loaded = True


def _unwrap_recs(raw):
    """层层解开 trackedApplications 的各种历史形态，返回 dict 数组；解不出返回 None。

    系统原生格式是 data（内嵌 bplist 数组，取证 layout_table_full.json 铁证）。
    2026-11-24 事故中出现过三种形态：① bytes（原生 data）②裸 dict 数组
    （一度实验直写）③ int 数组（一份 bplist 的字节流被逐字节拆开的事故中间态）。
    ①②③只要内容能解出 dict 数组都能救；解不出返回 None 由调用方清空重建。"""
    if isinstance(raw, bytes):
        try:
            raw = plistlib.loads(raw)
        except Exception:
            return None
    if (isinstance(raw, list) and raw
            and all(isinstance(x, int) and 0 <= x <= 255 for x in raw)):
        try:  # int 数组：拼回字节流再解一层
            raw = plistlib.loads(bytes(raw))
        except Exception:
            return None
    if isinstance(raw, list) and all(isinstance(r, dict) for r in raw):
        return raw
    return None


def _load():
    """读文件，返回 (外层 dict, trackedApplications 记录列表)。"""
    with open(CC_PLIST, "rb") as f:
        outer = plistlib.load(f)
    recs = _unwrap_recs(outer.get("trackedApplications"))
    if recs is None:
        # 内容彻底解不开（连 int 拼回都救不回）：清空重建，启动同步马上会把
        # 配置里的目标态补写回来；系统对其余 App 会在它们建状态项时重新记录
        print("[PeaseBar] CC 记录内容解不开，清空重建（配置目标态随后补写）")
        recs = []
    return outer, recs


def record_bid(rec):
    """取记录的 bundle id：完整记录在 location.bundle._0，简单记录在 bundle._0。"""
    loc = rec.get("location") or rec
    b = loc.get("bundle") if isinstance(loc, dict) else None
    return (b or {}).get("_0")


def hidden_bids_now():
    """当前系统里 isAllowed=false 的 bundle id 集合（诊断用）。"""
    try:
        _, recs = _load()
    except Exception:
        return set()
    return {record_bid(r) for r in recs
            if r.get("isAllowed") is False and record_bid(r)}


def is_app_hidden(bid):
    """查一个 App 此刻的 CC 显隐状态（含前缀匹配）。

    True = 已藏；False = 有记录且显示；None = 管不了（无完整记录，
    例如 Apple 系统项或从未被系统跟踪过的 App），调用方据此回退拖拽。
    """
    try:
        _, recs = _load()
    except Exception:
        return None
    by_bid = {}
    for rec in recs:
        if "isAllowed" not in rec:
            continue
        b = record_bid(rec)
        if b:
            by_bid[b] = rec
    rec = by_bid.get(match_bid(bid, set(by_bid)))
    if rec is None:
        return None
    return rec["isAllowed"] is False


def match_bid(bid, known):
    """在已知 bid 集合里找 bid 的落点：精确优先，退化为包名前缀。

    盘点给的 bundle id 有时带子路径（CleanMyMac 的菜单宿主是
    com.macpaw.CleanMyMac5.Menu，而系统记录挂在 com.macpaw.CleanMyMac5），
    按「前缀 + 分段边界」匹配（com.a.b 不得匹配 com.a.bc）；多个命中取最短
    （最贴近盘点 bid 的安装主体）。无命中返回 None。
    """
    if bid in known:
        return bid
    hits = [k for k in known
            if k.startswith(bid + ".") or bid.startswith(k + ".")]
    if not hits:
        return None
    return min(hits, key=len)


def set_apps_allowed(bids, allowed, hard=True):
    """把 bids 里各 App 的 isAllowed 改成 allowed，返回实际改动的 bundle id 集合。

    只动已有完整记录（带 isAllowed 键）的第三方；PeaseBar 自己与 com.apple.*
    永不触碰。盘点 bid 与系统记录 bid 允许前缀差异（match_bid）。返回的是
    调用方传入的 bid（与配置/侧车同一口径），不是系统记录的落点 bid。

    hard=True（默认）：改完整套 apply_now 立即重画——菜单栏会空一下约 0.3s
    （MenuBarAgent 是整条菜单栏的渲染宿主，重启即闪断）。
    hard=False：只写盘 + 清 cfprefsd 缓存（零闪断），**改动不会立刻反映到栏上**，
    等下一次 hard apply（其它点击/周期核对/schedule_hard_apply 兜底）才生效——
    用于「点完图标后的收回」：用户注意力已离开菜单栏，闪断合并到不看的时刻。
    """
    want = {b for b in bids if not is_protected(b)}
    if not want:
        return set()
    outer, recs = _load()
    # 格式守卫：系统原生格式是 data（嵌套 bplist 数组）。裸数组/字节拆解数组
    # 系统解不开（读不出 isAllowed → 全部失效 → 图标回栏），哪怕内容能救、
    # 目标态一致也要重写一次把磁盘格式统一回原生 data 形态。
    needs_format_fix = not isinstance(outer.get("trackedApplications"), bytes)
    if needs_format_fix:
        print("[PeaseBar] CC 格式守卫：trackedApplications 不是原生 data 形态，"
              "本次写入统一修回")
    by_bid = {}
    for rec in recs:
        if "isAllowed" not in rec:
            continue
        b = record_bid(rec)
        if b:
            by_bid[b] = rec
    changed = set()
    for w in want:
        rec = by_bid.get(match_bid(w, set(by_bid)))
        if rec is not None and rec["isAllowed"] != allowed:
            rec["isAllowed"] = allowed
            changed.add(w)
    if not changed and not needs_format_fix:
        return set()
    # 本键以系统原生 data 格式（嵌套 bplist 数组）写回，整个 plist 由下面统一
    # dumps——裸数组系统解不开，绝不能直接塞
    outer["trackedApplications"] = plistlib.dumps(recs, fmt=plistlib.FMT_BINARY)
    # 原子写：先临时文件再 replace，避免被系统读到半截。
    # TCC 降级（2026-12-06 报障十二·续）：受保护目录（Apple 组容器）里创建
    # 新文件需要「App 管理」授权——换签洗掉授权后 open(tmp) 报 EPERM，整条
    # CC 通道静默瘫痪（应用改动无变化）。但覆写已有文件放行：此时直接覆写
    # 主文件。只对 PermissionError 降级（磁盘满等照抛，防截断主文件）；
    # plist 仅几十 KB，覆写窗口毫秒级，可接受。授权恢复后自动回到原子写。
    payload = plistlib.dumps(outer, fmt=plistlib.FMT_BINARY)
    tmp = CC_PLIST + ".peasebar.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(payload)
        os.replace(tmp, CC_PLIST)
    except PermissionError:
        print("[PeaseBar] CC 写入降级：无权创建临时文件（缺 App 管理授权），"
              "直接覆写主文件")
        with open(CC_PLIST, "wb") as f:
            f.write(payload)
    # 写后校验：重读必须能解回 dict 数组，否则如实上报不假装成功
    try:
        with open(CC_PLIST, "rb") as f:
            ok = _unwrap_recs(plistlib.load(f).get("trackedApplications")) is not None
        if not ok:
            print("[PeaseBar] CC 写后校验失败：重读 trackedApplications 解不出 dict 数组")
    except Exception as exc:  # noqa: BLE001
        print(f"[PeaseBar] CC 写后校验异常：{exc}")
    if hard:
        apply_now(pending={b: allowed for b in changed})
    else:
        # 软生效：只清偏好缓存（不重启 MenuBarAgent，零闪断）；标记待重画，
        # 等下一次 hard apply 或 schedule_hard_apply 兜底把它抹平。
        subprocess.run(["killall", "cfprefsd"], capture_output=True)
        global _pending_soft
        _pending_soft = True
        with _soft_lock:
            for b in changed:
                _soft_targets[b] = allowed
    return changed


# 软写后待重画标记：True=盘上状态与栏上实况可能不一致，需要一次 hard apply
_pending_soft = False
_soft_timer = None
# 软写自标清单 {bid: allowed}：兜底到期先补写盘（防系统回写旧值）再重画；
# 周期核对/实效自检据此免检「收回还挂在栏上」的正常中间态（2026-11-24
# 用户报障#5：刚点完应用就被自检当成漂移强制收回，菜单栏又闪一下）。
_soft_targets = {}
_soft_lock = threading.Lock()


def soft_pending_bids():
    """处于「已写盘、等重画」软生效中间的 bid 集合（调用方据此免检）。"""
    with _soft_lock:
        return set(_soft_targets)


# 去抖窗口：launchd 实测节流约 9s（连杀第 2 次 9.07s、第 3 次 9.04s），留足余量
HARD_APPLY_MIN_GAP = 11.0
_last_hard_apply = 0.0  # 上次真正 killall MenuBarAgent 的时刻（0=从未，首次必直通）


def apply_now(pending=None):
    """让改动生效：清 cfprefsd 缓存 + 重启 MenuBarAgent 重画（带 throttle 去抖）。

    真机铁证（2026-11-24 报障七）：launchd 对 MenuBarAgent 异常退出做指数退避
    （plist properties 带 exponential throttling）——首次 killall 0.03s 拉起，
    但 9s 内连杀第 2/3 次各要等 9s，全栏死屏叠加就是用户看到的「消失十几秒」
    （点弹窗图标=显回+收回两次 kill，应用改动后再点弹窗=又撞上窗口期）。
    去抖：距上次重画不足 HARD_APPLY_MIN_GAP 时不杀（旧实例照常渲染、菜单栏
    零感知），顺延到窗口结束后一次快重启（schedule_hard_apply 到期时 gap 已
    够，必走即时分支）。

    返回 True=本次真的重画了；False=被去抖顺延（改动已落盘，稍后生效）。
    pending：本次已写盘的 bid→目标态 dict（或 bid 集合）；被去抖时登记进
    「待重画」软写中间态，实效自检/周期核对据此免检，不把中间态误判成漂移。
    仅在必须立即反映实况时走这里；可延迟的场景用 set_apps_allowed(hard=False)。
    """
    global _pending_soft, _soft_timer, _last_hard_apply
    now = time.time()
    with _soft_lock:
        gap = now - _last_hard_apply
        throttled = 0 < gap < HARD_APPLY_MIN_GAP
        if throttled:
            if pending:
                pairs = list(pending.items()) if isinstance(pending, dict) \
                    else [(b, None) for b in pending]
                for b, a in pairs:
                    _soft_targets[b] = True if a is None else a
            # 无条件置待重画：哪怕本轮没有显隐目标（纯改序的 apply_now），
            # 顺延到期也必须真重画一次，否则新权重永不上栏
            _pending_soft = True
        else:
            _last_hard_apply = now
    if throttled:
        wait = HARD_APPLY_MIN_GAP - gap + 0.4
        print(f"[PeaseBar] CC 重画去抖：距上次重启仅 {round(gap, 1)}s，"
              f"顺延 {round(wait, 1)}s 合并生效（避开 launchd 节流的全栏空白）")
        schedule_hard_apply(wait)
        return False
    with _soft_lock:
        if _soft_timer is not None:
            _soft_timer.cancel()
            _soft_timer = None
        _pending_soft = False
        _soft_targets.clear()
    for proc in ("cfprefsd", "MenuBarAgent"):
        subprocess.run(["killall", proc], capture_output=True)
    # 给 launchd 拉起与首帧重画一点时间
    time.sleep(0.6)
    return True


def schedule_hard_apply(delay=15.0):
    """软写后兜底：delay 秒内若没被别的 hard apply 合并掉，就自己重画一次。

    去抖：多次 schedule 只留最后一个；期间任何 apply_now 会取消定时器（它已
    把软写一并生效）。到期时若 _pending_soft 已被抹平则零动作，不自找闪断。"""
    global _soft_timer
    with _soft_lock:
        if _soft_timer is not None:
            _soft_timer.cancel()

        def _fire():
            global _soft_timer
            with _soft_lock:
                _soft_timer = None
                targets = dict(_soft_targets)
            if not _pending_soft:
                return
            print("[PeaseBar] CC 软写兜底：后台重画一次，抹平待生效的显隐改动")
            # 先把软写目标补写盘一次：软写窗口里系统可能把旧值回写覆盖，
            # 不补写就只是把旧态重画回去，图标会「赖在栏上不收」
            for allowed in (True, False):
                bids = {b for b, a in targets.items() if a == allowed}
                if bids:
                    set_apps_allowed(bids, allowed, hard=False)
            apply_now()

        _soft_timer = threading.Timer(delay, _fire)
        _soft_timer.daemon = True
        _soft_timer.start()


# ---------------------------------------------------------------------------
# 输入法菜单通道（搜狗等输入法的菜单栏图标宿主是 com.apple.TextInputMenuAgent）
# ---------------------------------------------------------------------------
# 真机实证（2026-11-23）：TextInputMenuAgent 是 Apple 进程——CC 按 App 开关不管它
# （trackedApplications 不跟踪），⌘-拖也拖不动（movable 拒绝一切 com.apple.*），
# 但它的显隐由 com.apple.TextInputMenu 域的 visible 键控制，正是系统设置里
# 「在菜单栏中显示输入法菜单」开关的落盘位置：
# - 写 0 + killall TextInputMenuAgent → 图标从菜单栏消失，输入法照常可用；
# - 写 1 + killall TextInputMenuAgent → 图标回来。双向可逆、值不被系统改写。
# 对比死路：TextInputMenuAgent 域里的 NSStatusItem VisibleCC 键是运行时状态
# （进程每次启动把当前可见性写回去），killall 后自动回 1，控制不了。

INPUT_MENU_DOMAIN = "com.apple.TextInputMenu"
INPUT_MENU_AGENT = "com.apple.TextInputMenuAgent"


def input_menu_plist_path():
    return os.path.expanduser(
        "~/Library/Preferences/%s.plist" % INPUT_MENU_DOMAIN)


def input_menu_visible():
    """输入法菜单此刻是否显示（键不存在/读不到按系统默认的「显示」处理）。"""
    try:
        with open(input_menu_plist_path(), "rb") as f:
            return plistlib.load(f).get("visible", 1) == 1
    except Exception:
        return True


def set_input_menu_visible(show):
    """把输入法菜单设为显示（True）或隐藏（False），返回是否实际改动。

    值已一致时不写盘不重启（幂等——60s 周期核对反复调用时零打扰）。改动走
    defaults 写（经 cfprefsd 同步缓存，与系统设置开关同一落盘位置）+ killall
    TextInputMenuAgent（进程重启后按新值决定是否创建状态项）。
    """
    if input_menu_visible() == show:
        return False
    subprocess.run(
        ["defaults", "write", INPUT_MENU_DOMAIN, "visible",
         "-int", "1" if show else "0"], capture_output=True)
    subprocess.run(["killall", INPUT_MENU_AGENT], capture_output=True)
    # 给 launchd 拉起一点时间（图标消失/重现都不是瞬时的）
    time.sleep(0.6)
    return True
