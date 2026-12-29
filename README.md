# pdftoc

面向数字版 / 文本型 PDF（论文、电子书、技术手册、报告）的命令行工具：书签（目录大纲）检查、自动提取、文本化编排与写回，以及高效率压缩。支持批处理与 `--dry-run`。


## 演示视频

查看实战演示视频：[demo/pdftoc-demo.mp4](demo/pdftoc-demo.mp4)（展示 `extract` 自动提取目录、`validate` 校验、`process --link-toc` 写回精准跳转书签与无损压缩的完整流程）。

## 安装

需要 Python 3.10+。

```bash
pip install -e .
# 或
uv pip install -e .
```

安装后入口命令为 `pdftoc`。可选依赖系统里的 Ghostscript（`gs`）；未安装时自动回退到纯 Python 压缩路径。

## 快速开始

```bash
# 导出现有书签
pdftoc export paper.pdf -o paper.toc.txt --with-y

# 无书签时自动提取候选目录
pdftoc extract paper.pdf -o paper.toc.txt --method auto

# 校验并写回书签（打开 PDF 时展开书签栏）
pdftoc validate paper.pdf paper.toc.txt
pdftoc apply paper.pdf --toc paper.toc.txt -o paper.bookmarked.pdf --link-toc

# 默认无损压缩
pdftoc compress paper.pdf -o paper.compressed.pdf

# 写目录 + 压缩一次完成
pdftoc process paper.pdf --toc paper.toc.txt -o paper.processed.pdf --link-toc

# 批处理目录，2 个进程
pdftoc compress ./pdfs --out-dir ./out --jobs 2
```

## 子命令

| 命令 | 作用 |
| --- | --- |
| `export` | 导出现有书签为缩进文本 |
| `extract` | 从标题版式 / 印刷目录页生成候选 TOC |
| `validate` | 写回前检查页码、层级跳跃、非单调页码 |
| `apply` | 把 TOC 文本写成多级书签，并设置 `/PageMode /UseOutlines` |
| `compress` | 无损或按预设 / 目标体积压缩 |
| `process` | TOC + 压缩组合流程 |
| `batch` | `pdftoc batch compress ...` 形式的批处理别名 |

通用选项：`--jobs`、`--dry-run`、`--out-dir`、`-o`、`--password`、`-q`。

## TOC 文本语法

页码默认为 **1-based PDF 页码**。支持缩进层级（每级 2 空格或 1 个 Tab）以及 Markdown 标题层级。

```text
# 注释
@offset +2
@offset 1-8: +0
@offset 9-120: +2

Chapter 1 Introduction  1
  1.1 Background  2 @y=72.50
## 1.2 Related Work  4
```

规则：

- 一行一条：`<标题>  <页码>`，可选 `@y=<距页顶 pt>`。
- `@y` 使用距页面顶部的距离（与常见阅读器“跳到标题顶部”一致）。省略时，写回阶段会在目标页自动定位标题纵坐标。
- 出现 `@offset` 后，页码按**印刷页码**解释：`PDF页 = 印刷页 + offset`。
- `@offset +N` 为全局偏移；`@offset A-B: +N` 为印刷页闭区间偏移，便于前言 / 正文 / 索引使用不同偏移。
- `@printed-pages` / `@pdf-pages` 可强制页码解释方式。
- 罗马数字页码（如 `ii`）可用于前言。

`extract --include-subheadings`（默认关闭）会在上述结果的基础上，额外扫描正文中独立成行、左对齐、段前留白明显的斜体/粗体无编号小标题，按 `(页码, y)` 位置插入并嵌套在前一个标题之下（层级 = 上级 + 1）。图表注、公式、`a) b) c)` 字母编号项、参考文献/索引之后的内容，以及与已有编号标题重复的行会被过滤；新增条目沿用检测到的 `@offset` 印刷页码。默认关闭时输出与之前完全一致。例如在 486 页 Risken 样书上：默认 219 条印刷目录条目；加上该选项后共 369 条，人工精修版中 149 条无编号小标题全部找回（召回 149/149），新增条目精确率 149/150，对照 376 条人工版的整体重建率由 58.2% 提升到 97.9%。

```bash
pdftoc extract book.pdf -o book.toc.txt --method auto --include-subheadings
```

`extract --method printed` 会解析印刷目录行（含点线引导符、常见目录表头与 OCR 页码纠偏），并结合正文标题匹配与正文页眉/页脚印刷页码自动估计全局及分段 `@offset`。`extract --method headings` 综合字号、粗斜体，以及中英文编号模式（`Chapter 1`、`1.2.3`、`Appendix A`、`第一章`、`1.1`）。`extract --method auto` 会检测无可用 OCR 文字层的纯图 PDF 并直接报错提示先做 OCR，在 `printed` 与 `headings` 之间按质量分择优，并在遇到乱码/竖排等低质量 OCR 时输出警告。

## 压缩

- 默认 `--preset lossless`：对象流压缩、字体子集、资源去重、无用对象清理。保持矢量文字、可选文本层、书签、`/PageMode` 与内部链接。
- 有损预设：`balanced`、`ebook`、`screen`，主要重采样 / 重压缩图像，不栅格化页面。
- `--target-mb N`：从无损开始逐步提高压缩强度，直到接近目标体积。
- `--gs auto|on|off`：有损路径可选用 Ghostscript；`auto` 模式会自动跳过已采用 JBIG2 / MRC（JPX + 软掩膜）极致压缩的扫描书以避免体积反弹与无效耗时，且若输出破坏文本层则丢弃并回退。

压缩结束打印体积、降幅、页数、书签数、链接数与耗时。

## 常用命令

```bash
# 导出并带纵坐标，便于精修
pdftoc export manual.pdf -o manual.toc.txt --with-y

# 正文从印刷页 1 开始，封面+目录共 8 页
# TOC 文件写印刷页码并加：@offset +8

# 只给印刷目录页加可点击跳转，不插入页面、不改原内容流
pdftoc apply book.pdf --toc book.toc.txt --link-toc --toc-pages 2-3 -o book.nav.pdf

# 图像较多的讲义，目标约 8MB
pdftoc compress slides.pdf --target-mb 8 --preset ebook -o slides.small.pdf

# 预览批处理，不写文件
pdftoc process ./reports --toc-dir ./tocs --out-dir ./out --dry-run --jobs 0
```

同名旁路 TOC 会自动匹配：`paper.pdf` 对应 `paper.toc.txt` / `paper.txt`。

## 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 运行错误 |
| 2 | 用法或 TOC 校验失败 |
| 3 | 批处理部分失败 |
| 4 | 输入文件不存在或无法读取 |

## 开发与测试

```bash
pip install -e ".[dev]"
pytest
```

测试使用程序生成的多页数字 PDF（多级标题、印刷目录、图像与重复资源），覆盖导出、提取、偏移、校验、精确纵坐标写回、目录页链接、压缩保真与批处理。

性能说明：版面解析使用 `get_text("dict")` 时跳过图像解码，避免扫描书整页位图被解码；页数 ≥ 60 的大书在 `headings` 扫描和偏移检测的全书纯文本提取中会自动用多进程并行（`PDFTOC_NO_PARALLEL=1` 可关闭），有损压缩的图像降采样也会按页分块多进程处理，再把重写后的图像流写回原文档，书签、链接、文字层和目录页结构保持不变；支持带独立 `/SMask` 软掩膜的扫描图并行处理；遇到共享图像、内嵌图像或 `/Mask` 等无法安全对应的情况会在预检阶段快速回退到单进程处理。
