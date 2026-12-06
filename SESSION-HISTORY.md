# PeaseBar · 会话工作全档（用于切换账号后无缝续接）

> **这是本窗口全部对话与工程工作的完整快照。** 切账号会清空缓存与历史，回来后把本文件路径发给助手，即可立刻接上全部上下文。
>
> - **绝对路径**：`/Users/daydream/Project/PeaseBar/SESSION-HISTORY.md`
> - **归档时间**：2026-11-25
> - **一句话现状**：报障一~十一全部修复、真机取证、出包装机、`commit + push` 完成，314 单测全绿，正等用户实机复测反馈。**无进行中任务。**

---

## 0. 回来后怎么用这份文档

把上面绝对路径发给助手，说一句「**接着 PeaseBar 干，先读档**」即可。助手会：
1. 读本文件 → 立刻知道产品是什么、红线在哪、代码地图、修到哪、下一可能动作；
2. 若你报「报障十二」，按 §6 的取证流程（复现→定根因→小修→单测→commit→package.sh 出包→真机取证→更新 docs/DEVELOPMENT.md 的 T 台账）推进。

**最关键的三条纪律（务必延续）**：
- 产品代码**全程零鼠标模拟**（只有 `tmp/` 里的取证探针允许合成鼠标）。
- 交付必须 `bash scripts/package.sh`（稳定证书重签，TeamIdentifier=`37KWV797G8`），装 `/Applications`。
- 注释全中文、回复全中文；**宁少勿假**（没真实作用的假控件一律摘掉）；小节点 commit+push；`tmp/` 不提交。

---

## 1. 产品是什么

**PeaseBar** = macOS 菜单栏图标管理器（自研，不复制 [Thaw](https://github.com/thaw-app/Thaw)，只参考其业务逻辑与 UI 布局）。

**核心诉求（用户最初 & 至今未变）**：把不常用却被刘海/摄像头挡住的菜单栏图标，**真正从系统菜单栏隐藏**，收进一个可自定义的「三个点」下拉弹窗里；点弹窗里的图标就能唤起 App/弹其菜单。常用图标留在栏上，其余进弹窗。

**技术栈**：Python 3 + PyObjC（AppKit / Accessibility / Quartz）。包名 `peasebar/`。
**分支**：`swift-port`（曾试过 Swift 重写，用户否决，已回到 Python 主线；`swift/`、`peasebar-swift/` 是废弃实验残留，勿再走那条路）。
**Remote**：`https://github.com/PeaseAPI/PeaseBar.git`

---

## 2. 环境与关键路径

| 项 | 值 |
|---|---|
| 项目根 | `/Users/daydream/Project/PeaseBar` |
| 运行日志 | `~/Library/Logs/PeaseBar.log`（取证全靠 grep 这里） |
| 用户配置 | `~/Library/Preferences/com.pease.peasebar.config.json`（`panel_timeout`、隐藏序列等；报障十一取证时曾临时把 `panel_timeout=0` 防面板自收，**已恢复 8**） |
| 打包脚本 | `bash scripts/package.sh`（打包+重签+装 /Applications 一条龙） |
| 跑单测 | `python3 -m unittest discover -s tests -t .`（**无 pytest**；带 timeout） |
| 工程台账 | `docs/DEVELOPMENT.md`（T1~T114 逐条记录每次报障的根因与修法） |
| 取证计划 | `tmp/test-plan.md`（T43~T56 报障九/十/十一真机取证；tmp 不提交） |
| 通用点击探针 | `tmp/panel_click_probe.py [left\|right] [bid子串]` |

---

## 3. 代码地图（`peasebar/`，共 ~8865 行）

| 文件 | 职责 |
|---|---|
| `app.py` | 主程序入口、菜单栏「三个点」NSStatusItem、启动时全量按配置写 CC |
| `panel.py` | 下拉弹窗面板：图标格子（`_CellButton`）、左/右键接线 `onIconRightClick`、**显回链 `open_native_hidden_async`**（本窗口修改最多） |
| `settings.py` | 设置窗口 8 页；**布局页**（显隐两列选择框、拖拽排序、`sync_cc_now` 周期核对）；已摘「按名称排序」 |
| `ccnative.py` | **终极隐藏通道**：ControlCenter 按 App bundle-id 直写 `isAllowed`（不受栏容量限制）；`set_apps_allowed`/`apply_now`/`schedule_hard_apply`/不可控名单 |
| `trigger.py` | 触发一个菜单栏状态项（AXPress 优先，`_ladder` 阶梯；合成点击已停用） |
| `inventory.py` | 盘点当前菜单栏在线项（`list_items`） |
| `native_hide.py` | 原生隐藏伪项进盘点 |
| `sections.py` | 配置读写、分区、`item_key`、`section_label` |
| `menubar_drag.py` | 真实栏物理顺序（com.apple.MenuBar 权重表；总闸已关，不用鼠标模拟） |
| `mbrprefs.py` | 菜单栏偏好读写 |
| `control_item.py` | AX 状态项封装（关键字段 `el`——可操作的 AX 元素，可能为 None） |
| `capture.py` | 截图辅助 |
| `axutil.py` | Accessibility 工具 |
| `hotkeys.py` / `i18n.py` | 快捷键 / 六语言（简体中文默认 + 英/俄/法/德/繁） |

---

## 4. 隐藏/显回技术底座（理解这个才能改对）

1. **隐藏一个 App 图标** = `ccnative.set_apps_allowed([bid], allowed=False, hard=...)` 写 ControlCenter 的 `isAllowed=false`。
   - `hard=True`：立即 `killall MenuBarAgent` 重画（会白闪一下）。
   - `hard=False`（soft）：只写盘，等 Agent 自然重启生效（周期核对 60s tick 用它）。
2. **`apply_now()` 返回值语义**（关键）：`True` = 本次真的重画了栏；`False` = 距上次 <`HARD_APPLY_MIN_GAP`(11.0s) 被去抖、已 `schedule_hard_apply` 顺延。**只有返回 True 才能去读栏上实况**，否则读到的是旧状态会误判。
3. **显回（弹窗里点一个藏着的图标）** = 先让该项重新出现在栏上（必须 `hard` 重启 Agent），拿到它的 `item.el` 后才能 `trigger.open_item` 触发/弹菜单。**「存在」≠「可操作」**：Agent 刚重启时状态项已注册但 `el` 还没建好。
4. **不可控名单 `unmanageable`**：某些 App（OneDrive/ToDesk/Synology/OneSwitch/QQ 家族）系统不真按 isAllowed 藏，写盘无效 → 记入名单停止重试，避免反复闪栏。`match_bid` 处理盘点 bid 带子路径的情况。名单是**进程内存态**，装机重启后归零重学。
5. **物理边界（既定结论 T112/T113）**：图标藏着的必须先显回才能弹其菜单，一次 ≤0.3s 微闪是通道成本，无法消除；QQ/钉钉那一家 `el` 永远缺失 → 首次弹后学习、之后直通告知「已为你启动/没图标可显回」。

---

## 5. 报障修复时间线（按 commit 为准，新→旧）

> 每条 = 用户症状 → 根因 → 修法。`docs/DEVELOPMENT.md` 有对应 T 号详录。

### 报障十一（本窗口主体，commit `f264290` / docs `5f830a6` T114）
**症状**：①弹窗内**所有**图标右键彻底没反应（回归）②未启动 App 的图标左键没反应③App 自启动后图标永久滞留菜单栏不回弹窗（配置仍显示隐藏）④布局页「按名称排序」没用要求移除。

**根因**：
- ①报障九/十把显回轮询提速成「盘点一出现该 bid 就取项」，但 Agent 刚重启时 `item.el is None` → 直接 `trigger.open_item` 落 `_synth_right_click`（已停用）→「反应=无」→ 且 `prefer_menu and not result[1]` 把 ToDesk/Qoder **误加 `_menu_unsupported`** → 之后右键走同步段直通，面板已 `self.close()`、消息只写日志不上屏 =「完全没反应」。（旧包真机复现：右键后 pid 变=白闪 + 末端「合成点击已停用，反应=无」。）
- ③盘上 `isAllowed` 早已是 false，App 自启动把图标重新注册回栏 → `set_apps_allowed` 判「无变化」**不写盘也不置 soft 目标** → soft 又从不重启 Agent → 图标永久泄在栏上。

**修法**（4 组，均在 `panel.py` / `settings.py`）：
1. **显回等 `el` 就绪**：`el_ready_by = now+4.0` 封顶；轮询出口 `if item is not None and (item.el is not None or time.time() >= el_ready_by): break`；到封顶 el 仍 None（QQ 家族硬边界）才补 `sleep(0.6)`。
2. **未启动左键启动**：`_app_running(bid)` False 时左键 `subprocess.run(["open","-b",bid])` 启动（零写盘零杀 Agent，报「App 本没在跑，已为你启动」）；右键维持告知不启动。
3. **soft 漏网收回**：soft 分支拿栏上实况兜底，`leaked = cfg_hidden ∩ online_now − inflight − soft_pending − unmanageable − protected`；`if leaked and ccnative.apply_now():` **仅真重画**才双读止血（`sleep(2.0)`+`1.5` 连续两读仍在栏上→`mark_unmanageable`），被顺延返回 False 时绝不读（防报障十式误标、防每分钟白闪回归）。
4. **移除布局页「按名称排序」**：删 sb 按钮与 `onSortSection_` handler，保留 ⌄ 反转/恢复默认；顶部 docstring 同步。

**测试**：`test_soft模式零闪断只写盘` 契约重写（漏网→`applied==[True]`一次；无漏网→`applied==[]`反证；硬模式仍一次）；`_click` 加 `launches` 记录 + `mock.patch("subprocess.run")` 桩；新增 `test_右键遇未启动App不启动只告知`。**314 全绿**。
**真机取证**：T52 新包右键 Qoder/ToDesk→「AXPress 生效（err=-25204，1 个新窗口），反应=有」✓；T53 退出 Snapzy 左键→「已为你启动」pid 拉起、MenuBarAgent 98556→98556 零闪 ✓；T56 布局页 AX 遍历无「按名称排序」✓；**T55 造漏网因沙箱 shell 无 CC plist 写权（TCC `Operation not permitted`）如实记「未取得」，不伪造**。

### 报障十（commit `5109453` / docs `3f7ccda` T113）
消灭「应用改动」连锁重闪 + QQ 类弹窗点击分流（双读自检、reopen 双判据、右键学习直通）。

### 提速与右键接线（commit `2cc32f6` / `3294ea4` / `ef37dd5` / docs `d16bbc4` T111/T112）
reopen 直达学习 + 显回链压缩；显回后等稳定 0.6s；面板格子接住右键转 `onIconRightClick`；竞品零闪机制研究结论=「通道≠语言」。

### 报障七（commit `e593e19`）
`apply_now` 加 launchd 节流去抖，根除连杀导致全栏死屏十几秒。

### 布局页大改（commit `3f10912` / `7605c7a`）
对标竞品改单列清单：行首复选框管显隐、整行拖拽排序；二改用行尾「显示/隐藏」两列选择框。

### 报障四 / 不可控图标（commit `b7bae4b` / `34af8ae` / `00ed259`）
修 OneDrive/ToDesk/Synology 两头消失；显回补写防翻转 + 藏放合并一次 apply + 名单改 TTL；不可控名单按栏上实况归可见区。

### UI 崩点修复（commit `7e053d2` / `d19e0f3`）
`wrapLabelWithString_` 在本 PyObjC 桥不存在致布局页 build 中断 → 改 `_mk_wrap_label`；单行 cell 与 `lineBreakMode=4` 截尾坑终修。

### 整改第一批（commit `19ce219` / `b4d5e55`）
不可控名单收敛闪断根因 + tick 软写零闪断 + PeaseBar 进布局页改序 + 死代码整块清除；`record_hidden` 幂等短路（侧车不再每分钟假变更）。

### 零鼠标改序（commit `6f659db` / `53d7a11`）
应用改动零鼠标改真实栏物理顺序（com.apple.MenuBar 权重表通道）；**彻底停用一切鼠标模拟**，拖拽总闸关闭。

### 早期基线（commit `1fbcbbb` ~ `4d4c197`）
- `ff946af` 弹窗空事故三重修复（CC 原生 data 格式守卫 + int 拆解救援 + config 半盲写回防线）
- `ba3324d` 新增 `scripts/package.sh`
- `085f35e` 设置页诚实化：12 页缩 8 页摘全部假控件、去 Thaw 化
- `88cb131` 终极隐藏通道 CC 直写、`368905d` 面板紧凑化一排 12 枚、`1fbcbbb` 六语言 i18n
- `4d4c197` first commit

---

## 6. 报障处理标准流程（下次照做）

1. **取证**：`grep '\[PeaseBar\] 触发' ~/Library/Logs/PeaseBar.log` 看触发链；必要时 `tmp/panel_click_probe.py left|right <bid>` 真机复现，观察 MenuBarAgent pid 变（`pgrep -x MenuBarAgent`）与末端日志。取证前可临时 `config.json panel_timeout=0`（**毕恢复 8**）。
2. **定根因**：读相关函数全貌（勿只读片段），沿数据流找断点。
3. **小修**：改 `peasebar/` 产品码，**同步改对应单测**（钉住新契约，写反证防回归）。
4. **跑测**：`python3 -m unittest discover -s tests -t .`（目标全绿，当前 314）。
5. **提交**：中文 commit message，`git commit && git push origin swift-port`。
6. **出包装机**：`bash scripts/package.sh`（验证签名）。
7. **真机取证**：逐条复现症状已消失；结果写 `tmp/test-plan.md`（Tnn 递增）。
8. **落台账**：`docs/DEVELOPMENT.md` 末尾插 `| Tnn | 报障X：根因/修法 |`，再 commit+push docs。
9. 若有可复用教训 → `UpdateMemory`（common_pitfalls_experience）。

**已知取证坑**：pgrep 大小写敏感（进程名 `Snapzy` 非 `snapzy`）；显回链末端日志要等 15-18s（去抖顺延）；沙箱 shell 无 CC plist 写权（TCC），造漏网类场景可能「证据未取得」——**如实记录，绝不伪造**。

---

## 7. 当前状态快照

- **HEAD**：`5f830a6`（= `origin/swift-port`，已 push，工作区干净）。
- **总提交数**：76（首 `4d4c197`）。
- **装机**：报障十一正式包（package.sh，签名 OK）。
- **单测**：314 全绿。
- **不可控名单**：现只剩 `studio.fireball.OneSwitch`。
- **内存学习表**：`_menu_unsupported` / `_reopen_learned` 装机重启后已归零，会重新学习。
- **配置隐藏键**：11 项。

---

## 8. 下一步 / 用户可能的诉求

**无进行中任务，等实机复测。** 若用户回报：
- 右键显回后某 App 菜单仍弹不出 / 漏网图标超 60s 未收回 → 按 §6 走「报障十二」。
- 希望把「已为你启动 / 没图标可显回」这类**只写日志的反馈做成用户可见 UI 通道** → 本轮已确认「只写日志的反馈等于没有反馈」是真实产品缺口，但**需用户确认后再开工**，勿擅自扩展。

---

## 附：本窗口涉及的文件（新→旧）

- 改：`peasebar/panel.py`（显回等 el 就绪 + 未启动左键启动）
- 改：`peasebar/settings.py`（soft 漏网收回块 + 移除按名称排序 + docstring）
- 改：`tests/test_panel_native.py`（`_click` 加 launches+subprocess 桩、新例、3 值解包）
- 改：`tests/test_settings_real_bar.py`（soft 契约重写）
- 改：`docs/DEVELOPMENT.md`（T113、T114）
- 新建：`tmp/panel_click_probe.py`；追加：`tmp/test-plan.md`（T50-T56）
- 记忆：`3cea1749`（坑：提速抢跑取未就绪 AX 元素致右键全线误判）
