# WF-CN Mod Tools · 世界弹射物语（国服）离线数据修改工具链

## 从像素 JSON 生成小人动作（离线）

先按 profiles/README.md 配置本地视图。角色参数用现有角色 ID 或 scratch 草稿 ID。
正、背面必填，躺倒可选。输入是 palette + grid 或五层 JSON，按原色解码，去掉半透明黑影。
引擎、MIT 许可与来源提交见 [vendor/pixelizer](wf/studio/vendor/pixelizer/)。

~~~sh
python -m wf.studio.draft pixel-from-json 123456 --front a.json --back b.json --out-dir preview
python -m wf.studio.draft pixel-from-json 123456 --front a.json --back b.json --liedown c.json --actions neutral walk_front walk_back --save
~~~

默认只预览。--out-dir 输出底图、256×256 动作帧和 manifest.json，省略时帧随 JSON 以 base64 PNG 返回。
--save 按动作写入 pixel_action，沿用草稿态待机地线和原动作总时长。省略 --actions 时生成已有槽位的待机及
[像素工坊](docs/studio/README.md)七个程序化动作。缺少躺倒时沿用工坊的正面旋转方案。
默认保留 skill_ready、special_land、special_pose，逐项见 preserved。

每张像素 JSON 可在 meta 中加 `"center_x": 6`，表示原画布从 0 数起的第 6 列对齐帧框 x=128。
裁透明边时自动换算。省略时按裁后宽度居中，程序旋转帧始终按旋转后宽度居中。

用 `python -m wf.studio.draft pixel-from-json 123456 --front front.json --back back.json --frames frames.json --save`
覆盖手画动作。以下 frames.json 示例适用于总长 24 帧的正面走路。

~~~json
{
  "walk_front": [
    {"path": "front.json", "duration": 6, "dy": 0},
    {"path": "steps/left.json", "duration": 6, "dy": 1},
    {"path": "front.json", "duration": 6, "dy": 0},
    {"path": "steps/right.json", "duration": 6, "dy": 1}
  ]
}
~~~

path 必须是清单目录内的相对路径。duration 是正整数帧数，dy 是脚底相对 y=128 的整数偏移，向下为正，
手画帧不再叠加待机地线。沿用工坊检查，非末尾动作必须保持总长，末尾动作也不能覆盖序列外端点。
支持 pixelart 的 neutral、walk_front、walk_back、kachidoki、into_coffin、ghost_raise、ghost_neutral、
revive、skill_ready 和 special 的 special_land、special_pose。未提供的动作按默认规则处理。
--actions 同时筛选手画和合成动作，实际重画的动作从 preserved 移除。

继续使用已有 draft build 编译游戏四件，未改动的 special 族沿用原资源。


面向 [DontBeAlarmed/startpoint-cn](https://github.com/DontBeAlarmed/startpoint-cn) 本地服务端的离线数据修改与可视化创作工具链：支持角色基础数值（HP/ATK）、词条、队长技、面板文案、立绘、像素小人、语音、BOSS 副本与武器的查看、草稿编辑、门禁校验及本地 CDN 增量热更下发。

## ⚠️ 免责声明

- 本工具仅限个人在**本机或家庭局域网自建环境**下用于学习与技术研究，仅针对**使用者自行合法拥有**的游戏资源进行离线修改；切勿将服务端端口（尤其是管理端口）暴露至公网。
- **本仓库不包含、不分发任何客户端 APK、官方 CDN 数据包、立绘、像素或语音等游戏本体资产，也不提供任何下载渠道**；所有工具只读取使用者在本机自行准备的文件。
- 修改联网正式服数据、用于作弊或任何商业用途均可能违反相关服务条款与法律法规，一切风险与后果由使用者自行承担。
- 逆向所得的字段语义与编解码实现仅供技术交流；上游开源生态（`wfax` / `wdfp-extractor`）已公开同类资源解析逻辑。

## 我想做什么

| 你想做的事 | 从这里开始 |
|---|---|
| **零基础从头搭环境，亲手改一次角色 HP 并还原** | **[新手入门教程（00 → 07）](docs/tutorial/00-开始之前.md)** |
| **打开可视化 Studio 编辑台（只写草稿、不改现网）** | [06｜打开编辑台](docs/tutorial/06-打开编辑台.md) · [编辑台详细说明](docs/studio/README.md) |
| **改角色词条、队长技、面板文案、技能倍率或基础 HP/ATK** | [改词条与数值](docs/guide/改词条与数值.md) · [词条与文案规范](docs/experience/词条与文案规范.md) |
| **克隆模板角色，换上立绘/像素/语音做成全新自制角色** | [做新角色](docs/guide/做新角色.md) |
| **生成本地候选交付包、隔离沙盒预演、热更发布与安全回滚** | [发布与回滚](docs/guide/发布与回滚.md) · [发布事故复盘](docs/experience/发布事故复盘.md) |
| **选择客户端档案、扫描自备 APK 能力、了解扩展 `wfx` 效果码** | [客户端补丁与APK](docs/guide/客户端补丁与APK.md) |
| **把 Mod 导出成分享包，或安全装载他人的分享包** | [分享包](docs/guide/分享包.md) |
| **查命令行报错、「改了没生效」或游戏弹窗崩溃码** | [07｜报错对照表](docs/tutorial/07-报错对照表.md) · [崩溃码速查](docs/experience/崩溃码速查.md) |
| **检索全部现行技术文档、字段手册与历史档案** | **[仓库文档总目录（docs/README.md）](docs/README.md)** |

## 环境与快速配置

- **运行环境**：Windows 10 / 11（64 位推荐）；**Python ≥ 3.11**（运行依赖见 [`requirements.txt`](requirements.txt)，开发测试依赖见 [`requirements-dev.txt`](requirements-dev.txt)）；**Node.js ≥ 20.12.0**（构建 `studio/` 前端及运行上游 `startpoint-cn` 服务端）。
- **本机路径配置**：在仓库根目录将 [`profiles/example.json`](profiles/example.json) 复制为 **`profiles/local.json`**（已被 Git 忽略），填入本机物化后的 `store`（`.../production/upload`）与 `startpoint-cn` 服务端目录。解析优先级为 **`WF_*` 环境变量 > `profiles/local.json`**，工具不做隐式全盘扫描（字段说明见 [`profiles/README.md`](profiles/README.md)，手把手步骤见 [04｜配置工具](docs/tutorial/04-配置工具.md)）。
- **常用入口**（均在仓库根目录执行，无需加旧版 `mod-tools/` 前缀）：

  | 命令 | 说明 |
  |---|---|
  | `python -m pip install -r requirements.txt` | 首次使用先安装 Python 运行依赖 |
  | `python wf_store_materialize.py --help` | 查看从服务端 `.cdn/cn` 本地物化可读写 `store` 的参数 |
  | `python wf_selftest.py` | 运行 20 项只读环境与往返自检 |
  | `python wf_gui.py` | 启动传统网页修改器（`http://127.0.0.1:8765`） |
  | `studio.bat` | 启动 Studio 编辑台（`http://127.0.0.1:8790`），前端缺失或过期时先构建；参数原样传给后端 |
  | `python -m wf.studio doctor` | 编辑台首跑体检：逐项列出缺什么、怎么修 |
  | `python -m wf.studio --view local` | 不用脚本、按命名视图启动编辑台（需先构建 `studio/`） |

## 目录说明

| 目录 / 文件 | 说明 |
|---|---|
| `wf/` | 核心 Python 包：分层只读视图 `wf.view`、编辑台后端 `wf.studio`、数值/文案变更集 `wf.balance` / `wf.text`、交付门禁 `wf.deliver`、APK 能力检查 `wf.apk` 等 |
| `wf_*.py` / `wfx_*.py` | 根目录命令行与图形修改器脚本入口（`wf_store_materialize.py`、`wf_selftest.py`、`wf_gui.py`、`wf_publish.py`、`wf_character_flow.py`、`wf_dev_catalog.py`、`wfx_gate.py` 等） |
| `studio/` | Studio 编辑台前端工程（Preact + TypeScript，首次使用在 `studio/` 下执行 `npm install && npm run build`） |
| `wf_release_v1/`、`release-contracts/` | `.wf-release.zip` 独立发行包构建、校验、本机受管安装与事务回滚实现 |
| `profiles/` | 本机路径配置模板 `profiles/example.json` 与说明；个人配置保存至 `profiles/local.json` |
| `docs/` | 新手教程 `tutorial/`、任务手册 `guide/`、避坑经验 `experience/`、编辑台专题 `studio/` 等，总目录见 [`docs/README.md`](docs/README.md) |
| `schemas/`、`data/`、`templates/`、`recipes/` | JSON Schema、枚举与注册表数据、资源模板及离线复现配方（详见 [`recipes/README.md`](recipes/README.md)） |
| `scripts/`、`tests/` | 仓库卫生检查脚本（如 `scripts/check_no_hardcoded_paths.py`）与 `pytest` 回归测试套件 |
| `work/` | 运行时本地工作区（Git 忽略）：存放编辑台草稿 `studio-drafts/`、候选交付包、改动日志与临时产物 |
| `CN-Mod字段手册.md`、`词条条件代码全表.md`、`ability_enum_map.json`、`WF_PATHLIST_recovered.txt` | 字段语义手册、枚举映射与哈希路径表（后三项由工具在运行时直接读取，请保留在根目录） |
| `archive/` | 已冻结的历史专项脚本与旧归档，不作为日常入口 |

## 致谢

- [Duosion/starpoint](https://github.com/Duosion/starpoint) · [DontBeAlarmed/startpoint-cn](https://github.com/DontBeAlarmed/startpoint-cn) — 服务端模拟器
- [wfax](https://github.com/blead/wfax) · [wdfp-extractor](https://github.com/ScripterSugar/wdfp-extractor) — 资源提取与格式转换

## License

GPL-3.0-or-later（与上游 `startpoint-cn` 一致）。
