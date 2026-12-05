# obsidian 五问审计（2026-12-05，子代理 fq-a16）

基线：`git -C obsidian rev-parse --short=12 HEAD` = `ad4e413c672c`，审计开始时工作树干净。
规模：5 个脚本 2,440 行（`dedup_and_reindex.py` 668 / `kb_health.py` 487 / `kb_search.py` 771 /
`merge_to_disk.py` 307 / `smart_rerank.py` 207），另有 `eval/run_cases.py` 与 `tests/`。
KB 数据不在本机（`E:/peS2o_kb_faiss` 为原作者路径），所有搜索类测量用 `tests/_mocks.py` 的
100 篇 mock KB；真实 580,285 向量的延迟未测量（README 已标 historical，见 README:3）。

## 1. 性能 ×100

先测，不猜：

| 路径 | 修前 | 修后 | 命令 |
|---|---|---|---|
| `make eval`（mock 单测） | **24.62 s** | **1.09 s** | `nice -n 10 timeout 120 make eval` |
| 单测自身耗时 | 19 tests / 19.551 s | 21 tests / 0.620 s | `python3 -X utf8 -m unittest ...` |
| mock 搜索进程总耗时 | ~30.1 s（import 占 30.07 s） | 0.69 s（`import kb_search`） | `/usr/bin/time -f %e python3 -c ...` |
| mock 单次查询（n=10，100 向量） | 1.80 ms/query | 同左（未被本次改动触及） | 20 次循环均值 |
| `expand_query` | 0.010 ms | 同左 | 同上 |

根因（cProfile 106 s 采样）：单测进程 100% 的时间花在 import torch/transformers，
而真正干活的 `kb_search.load_resources()` 根本没用上它们（mock 已注入 model）。本机
`import sentence_transformers` 实测 **30.07 s**。

裁决：**100× 不采纳**（不可达）。测量到的地板：mock 查询 1.8 ms/次、进程 import 0.69 s；
100× 意味着单测 <0.25 s，只能靠删掉 faiss 与 19 项断言换来，属于「缩功能凑指标」，题面禁止。
**采纳实测 22.6×**（`make eval` 24.62→1.09 s）与 **43×**（mock 搜索进程 30.07→0.69 s），
瓶颈写清楚：进程启动一次 = 0.69 s faiss import + 每查询 1.8 ms（真实 KB 上 FAISS top-k 与
embedding 会更大，未测量）。

## 2. 删掉一半代码，保留功能

- 归一化后重复行：非测试 5 脚本共 2,440 行，跨文件重复的非空非注释行 **189 处 = 7.7%**（sha1 逐行去重，
  `len(line)>12`）；重复的都是 argparse 样板、`log()`、KB 常量一类。
- 顶层函数/类零引用：**0 个**（AST 扫 5 个脚本 + tests；只发现 `tests/_mocks.py:189`
  `teardown_mock_kb` 零引用，但它是测试清理工具，删不得）。
- 静态检查：`ruff check --select F,E9` **6 项**，全是 F841 死变量
  （`dedup_and_reindex.py:277 found_set`、`kb_search.py:351 venue`、`:481 timed_out`、`:700 results`，
  余下 2 项在测试里）。

裁决：**不采纳「删一半」**。功能单元=5 个脚本 × 各自 4+ 阶段流水线（dedup 668 行里包含
checkpoint 续跑、磁盘预算、原子 swap），删 50% 必然砍阶段；实测可安全回收的天花板约
189 行重复 + 4 个死变量 ≈ **8%**，不是 50%。

## 3. 找出所有边界与漏洞

已修（P1，真漏洞，RED→GREEN）：

1. `obsidian/kb_search.py` 的 `load_resources()` 在 `_model is None` 判断**之前**无条件
   `from sentence_transformers import SentenceTransformer`。mock 注入（`tests/_mocks.py:170` 的
   `setup_mock_kb()`）之后仍会强制 import torch/transformers：
   - RED（修前，`sys.modules['sentence_transformers']=None` + mock 注入）：2/2
     `ModuleNotFoundError: import of sentence_transformers halted; None in sys.modules`，
     `Ran 2 tests in 0.024s / FAILED (errors=2)`；
   - 修法：import 移进 `if _model is None:` 分支（`kb_search.py:162`）；
   - GREEN：`21 tests OK`，`make eval` 1.09 s，`eval/run_cases.py` 仍 `20/20`。
   - 新增回归 `obsidian/tests/test_mock_injection.py`（2 项）；`Makefile:12` 与
     `.github/workflows/ci.yml:82` 已同时跑两个模块。

未修、已定位（按伤害排序）：

2. **`obsidian/merge_to_disk.py:220`**：Phase 4 用 `KB_DIR / 'kb_health.py'` 做合并后验证，但
   `kb_health.py` 在仓库根、不在 KB 目录（README 快速开始就是 repo 根跑）。真实用户（KB 与 repo
   分开）合并成功后必然 `FileNotFoundError`/exit 2，日志打「仍有 DANGER」——**成功被报成失败**。
   同类：`kb_health.py:48` 自己硬编码 `E:/peS2o_kb_faiss`，搬到哪里都读那一份。
3. **`obsidian/dedup_and_reindex.py:45`** `CHECKPOINT = Path(r'F:/temp/...')`、**`:61`**
   `open(r'F:\temp\dedup_run.log','a')`。本机实测（cwd=/tmp）：`d.log('probe-line')` 在 CWD
   造出文件名就是 `F:\temp\dedup_run.log` 的 22 B 文件，`try/except` 静默吞掉。
4. **`kb_search.py:166-170` 的 model_timeout 不是超时**：它只在 `SentenceTransformer(...)`
   返回**之后**比较耗时；慢加载照样卡满 30 s，然后 `_search_impl`（`kb_search.py:444-447`）
   把它当超时**返回空列表**——模型其实已经加载进全局变量，下一次查询又有结果。
   README:32/67 承诺的「超时后返回已 fetch 的部分结果」在此路径上是 `[]`，不是部分结果。
   同一处 `total_timeout` 只在结果循环里每条约 0.5 s 预算检查（`kb_search.py:480`），
   encode 与 `index.search` 不可中断（docstring 自己承认协作式）。
5. 配置源分裂：`dedup_and_reindex.py:42` 支持 `PES2O_KB_DIR`，`kb_search.py:52`、
   `kb_health.py:48`、`merge_to_disk.py:35` 全部硬编码 `E:/peS2o_kb_faiss`。同一台机器换 KB
   要改 3 个文件，且 merge↔health 的路径耦合（见 2）。
6. 已知设计边界（不修）：`smart_rerank.detect_ai_context` 的多词 `AI_HINTS` 永远不会命中
   （`q_tokens` 是单 token 集合），但 `eval/cases.jsonl` 的 EX-03 明确钉住
   `detect_ai_context('modal ceiling') == false`，改它就改口径；`RB-01` 同样钉住 int year 抛
   TypeError。两条记录在案，不算缺陷。

## 4. 假设无限时间，重审方案

最贵的决定是「**5 个独立脚本 + 各自硬编码 KB 路径**」，不是算法。证据：三处
`Path('E:/peS2o_kb_faiss')` + 一处 env、`merge_to_disk` 跨目录调 `kb_health`、测试只能靠
`kb_search._model = ...` 打全局变量才能跑（`tests/_mocks.py:170-196`）。

重做方案（1–2 h，可回滚，不改搜索语义）：
`config.py` 暴露 `KB_DIR = Path(os.environ.get('PES2O_KB_DIR', 'E:/peS2o_kb_faiss'))` + 各脚本加
`--kb-dir/--kb-ids` 覆盖；`merge_to_disk` 用 `Path(__file__).with_name('kb_health.py')`；
`kb_health` 从 config 取路径。收益：换 KB 零改码、mock 测试可换成注入 config、merge 验证不再耦合。
风险点：`kb_health.py:275` 的标题写死路径字符串，搬 config 时一并处理。

次贵决定：全局 `_model/_index/_conn` 单例 + 测试手动注入/清理（`teardown_mock_kb` 零调用点，
实际只有 `setUp/tearDown` 调）。长期应改成 `Resources` 对象注入 `search(..., resources=)`，
但改动面大（19 项测试全部走全局），本轮不动。

## 5. 顶级工程师打磨一遍

已落地：
- `kb_search.py`：惰性 import（`load_resources` 只在真要建模型时付 30 s）。
- 回归测试 `tests/test_mock_injection.py`（2 项，RED 可复现：2/2 ModuleNotFoundError）。
- `Makefile` 与 CI 同时跑新模块；CI 注释从「本地已知 8.5s」改为实测值（原注释与实测 19.5 s 差 2.3 倍，
  属文档-drift，本轮顺手修正）。
- README 增「2026-12-05 回归修复」小节 + 目录结构补 `test_mock_injection.py`，历史测量行不改。

仍待打磨（未做，列在待办）：
- `--selftest` 退出码语义：文件头只写「0 全过 / 1 失败 / 2 题库坏」，selftest 实际是
  「0=成功变红 / 3=仍全绿」（`eval/run_cases.py:159-161`），文档缺一句。
- 4 个 F841 死变量、189 处重复行。
- `merge_to_disk` 的 health 路径（见 §3 第 2 条）——这是用户可见的假失败，优先级最高。

## 待办 / 未做

1. `merge_to_disk.py:220` → `Path(__file__).with_name('kb_health.py')`；加一条 mock 测试（用临时目录
   伪造 KB 三件套 + 捕获 subprocess 参数即可，不必真跑 FAISS 合并）。
2. `config.py` 统一 KB_DIR（env `PES2O_KB_DIR`，默认保持 `E:/`）+ 三个脚本 `--kb-dir`；`dedup` 的
   checkpoint/log 也走 config，禁止在 CWD 造 `F:\temp\dedup_run.log` 这类文件。
3. `model_timeout` 要么改名为「加载后检查」并在 README 去掉「超时保护」承诺，要么把
   `SentenceTransformer(...)` 放线程/子进程 `join(timeout)` 真正可中断；后者要处理半初始化单例。
4. 清 4 个脚本死变量（F841），可选把重复的 argparse/log 提炼到 `_cli.py`（约 189 行，7.7%）。
5. README `--selftest` 退出码补一句（0/3 语义）。
6. 未测量：真实 580,285 向量 KB 的端到端延迟（本机无数据，README 已声明 historical）；
   真实 KB 上的 `merge_to_disk` 全流程（需 8 GB 索引，本机只有 20 G 磁盘余量，不跑）。

## 收尾

- 五条裁决：Q1 不采纳 100×（实测可得的 22.6× 已落地，瓶颈=进程 import 0.69 s + 1.8 ms/query）；
  Q2 不采纳删一半（可回收 7.7% 重复行 + 4 死变量）；Q3 采纳 1 条修复 + 4 条待修（merge 假失败最重）；
  Q4 采纳 config.py 统一（1–2 h）；Q5 采纳 3 项并落地，余 5 项进待办。
- 未做清单：上面待办 1–5；真实 KB 两项测量。
- 最值得先做：`merge_to_disk` 的 `kb_health` 路径——它让「合并成功」在标准部署里被报成 DANGER。
