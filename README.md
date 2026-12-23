# MIDI 体检 / midi_analyze

DSH 本地插件，注册工具 `midi_analyze`。它分析单个 `.mid/.midi` 或整个目录，按 manifest/批次分组返回紧凑排序摘要，并把完整报告写到磁盘。

## 安装

- 需要 DeepSeek Harness 0.3.0-rc.2（`engines.dsh: ^0.3.0-rc.2`）。
- 在 DSH 插件页把本仓库（GitHub：[dafeiyu-games/dsh-midi-analyze](https://github.com/dafeiyu-games/dsh-midi-analyze)，包名 `dsh-midi-analyze`）安装为本地插件或 GitHub 插件，启用后即可使用；插件会注册工具 `midi_analyze`。
- 本仓库代码以 MIT 许可发布。
- 配套的 MIDI 渲染插件：[dsh-midi-render](https://github.com/dafeiyu-games/dsh-midi-render)。

## 工具用法

```text
midi_analyze({ input: "产出/钢琴跑酷/seed_20261221" })
midi_analyze({ input: "作品/示例曲.mid", brief: true })
```

参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `input` | 必填 | 单个 MIDI 或目录，位于当前会话工作区内 |
| `out_dir` | `产出/分析/<输入名>` | 报告目录；非空时自动加数字后缀 |
| `overwrite` | `false` | 复用非空 `out_dir` |
| `recursive` | `true` | 目录递归扫描 |
| `top` | `10` | 工具返回每组前几名；磁盘摘要保留全部候选 |
| `brief` | `false` | 工具文本只给更短的行 |

工具返回：每组候选的排名、工程健康分、风险码、关键特征、每首完整报告的绝对路径；以及 `summary.json` / `summary.md`。工具自己不会把完整报告全部喷到上下文里。

## 落盘结构

```text
<out_dir>/
├── summary.json          # 全部候选的紧凑排序（含分项分），不截断
├── summary.md
└── reports/
    ├── map_001.json      # 单首完整 JSON
    ├── map_001.md
    └── ...
```

每首完整 JSON 不包含逐音符转储。JSON 里的私有缓存已被去掉，音符列表只留在内存分析阶段。

## 同批排序

- 有 manifest 的文件按 manifest 分组，组名形如 `seed_20261221 · piano_map_generate`。
- 没有 manifest 的文件按所在目录分组。
- **只组内排序**，不把不同批次或不同生成器的分数硬混在一起。
- 组内排序：总分降序 → 警告数升序 → 文件名。
- `--brief` / `brief: true` 只缩短文本，不改分数与落盘报告。

## 标题与 manifest

从附近的 `manifest.json` 按 MIDI 文件路径匹配，读取 `title → name → id → 文件名`，并合并声明的 `key/mode/tempo/meter/bars/form/noteCount` 等。

只把以下字段当成结构校验：tempo、meter、bars、duration、note count、left-hand count。`key/mode` 是启发式估计，只放进 checks，不直接当成结构不一致。两个生成器的 `form` 会作为声明结构覆盖段数、标签、重复度，实测分段保留在 `structure.inferred`。

## 闸门与风险

直接 `fail`（不参与排序，但仍会写完整报告）：

- 解析错误
- 无音符、时长为空、有效发声时间过短
- 全曲力度极低（近似静音）
- 满力度饱和：≥98% 音符力度为 127 且均值 ≥126
- 音符密度 ≥60 notes/s（极端密度）

**MIDI 没有音频波形，所以“削波”检查实际是满力度饱和代理。** 需要真实音频削波分析得先渲染成音频。

其余问题记为 `warn` 并给证据：空小节、旋律音域过挤/过散、跳进比例偏高、动机/段落重复偏高、节奏型跨小节重复偏高、力度过平、调性拟合偏弱、分段调性摇摆、调外音偏多、不协和偏高、长时间未解决挂留、收束未落主音、末尾空白偏长、manifest 不一致、解析警告、只有打击乐没有有音高音符等。

未解决挂留的风险阈值有意设得很保守（≥10 个候选且级进解决率 <15%），避免把普通跨和弦延留音都当成问题。完整报告仍会列出全部挂留候选数量和解决率。

## 工程健康分（不是听感评分）

1–10 分，明确标 `kind: engineering_health`。分项：节奏、旋律、和声、结构、力度、收束，外加总体；同时保留 `raw_components`（未扣风险分）和 `penalties`（风险扣分来源）。

它是启发式工程体检，不是“好不好听”的裁判。**不要求人耳复核，也不用人耳复核卡流程**；想抽查再听，不想听就直接按分数、风险、关键特征和候选排序自己挑。

## CLI

工作区根目录：

```powershell
# 紧凑摘要（CLI 不写文件，除非给 --out）
python lib/cli.py "产出\钢琴跑酷\seed_20261221"

# 写完整报告 + 摘要，并只显示每组前 3
python lib/cli.py "产出\钢琴跑酷\seed_20261221" --out "产出\分析\跑酷-20261221" --top 3

# 只给每首一行
python lib/cli.py "作品\示例曲.mid" --brief

# 机器 JSON；完整摘要落盘时用 summary.json
python lib/cli.py "产出\钢琴纯音乐\seed_20261229" --json

# 旧的单首长报告
python lib/cli.py "作品\示例曲.mid" --full

# 旧调试开关：逐音符
python lib/cli.py "作品\示例曲.mid" --notes
```

`--json` 默认输出截到 `--top` 的紧凑摘要；`--out` 下的 `summary.json` 不截断。`--full --json` 输出单首完整 JSON。

## 限制

- 主旋律线：生成器文件优先用 manifest 布局（右手轨 / `pitch_min` 以上），普通文件按声部质量推断；多声部、同轨和弦时是高置信近似，可能是 skyline。
- 结构：有声明 `form` 时用声明结构；没有时用逐小节特征新颖度分段，强峰找不到会退化为等长 8 小节块并标记 `fallback_used`。
- 调性/调式：基于音级分布、当前调内覆盖、主音强调和候选差距的启发式拟合；`confidence` 是拟合值，不是概率。
- 不分析音频音色、混音、演唱、歌词或真实听感；不渲染音频。

## 测试

```powershell
python test/test_analyzer.py
node test/tool-smoke.mjs
```

两个测试都会自己生成 MIDI 夹具，不依赖仓库外的样本文件。CLI 与测试只用 Python 标准库和 Node 内置模块（Node 18+）。
