![Sortly Vision · Photo Ratings 和 RAW Pair](cover.svg)

# Sortly Vision

简体中文 · [English](README.en.md) · [Mac 应用官网](https://sortlyvision.com/) · [版本发布](https://github.com/SJ-Sortly/Sortly-Vision/releases) · [测试](https://github.com/SJ-Sortly/Sortly-Vision/actions)

**把相机里挑好的照片找出来，再核对每一张原片。** 这个仓库提供两个独立的 Python 工具。都在本地运行，只读取需要的信息，无需上传照片。

| 想做什么 | 工具 | 读取范围 |
| --- | --- | --- |
| 找出在相机里标过四星、五星的照片 | [Photo Ratings](photo_ratings.py) | 文件内嵌的标准星级 |
| 发现缺少 RAW 或 JPEG 的照片组 | [RAW Pair](raw_pair.py) | 文件名与目录结构 |

## 从一张存储卡开始

需要 Python 3.10 或更高版本。下载并解压[源码包](https://github.com/SJ-Sortly/Sortly-Vision/archive/refs/heads/main.zip)，在解压后的目录打开终端。两个脚本只用 Python 标准库，可以直接运行。把示例中的 `DCIM` 换成你的照片文件夹路径。

```sh
python3 photo_ratings.py -r --min-stars 4 "DCIM"
python3 raw_pair.py -r --issues-only "DCIM"
```

例如，同一文件夹里有 `001.NEF`、`001.JPG` 和 `002.NEF`。RAW Pair 会报告缺少的 JPEG，同时把完整的那一组计入总数。

```text
MISSING JPEG  DCIM/002.NEF
1 paired | 0 missing RAW | 1 missing JPEG | 0 ambiguous | 0 conflicts | 0 errors
```

两条命令都支持多个路径、`--recursive`（递归）和 `--json`。如需长期使用，可在虚拟环境里一次安装两条命令。Windows 用户可以把 `python3` 换成 `py`。

```sh
python3 -m pip install .
photo-ratings --help
raw-pair --help
```

## Photo Ratings

按 EXIF Rating、EXIF RatingPercent、XMP Rating 的优先级读取星级，无需解码整张照片。目录扫描识别 JPEG、经典 TIFF 和部分使用 TIFF 结构的 NEF、NRW、DNG、ARW、CR2。单独传入文件时按文件头识别格式。

```python
from photo_ratings import read_rating

result = read_rating("DCIM/001.JPG")
if result["rating_state"] == "rated":
    print(result["rating"], result["rating_source"])
```

- `rated` 表示读取到 1 至 5 星。`unrated` 表示标准字段为空缺或显式为 0。
- `unsupported` 表示该格式或评分方式暂不支持。`error` 表示读取失败或数据异常。这两种情况的 `rating` 都是 `None`。
- 暂不解析单独的 XMP 文件、扩展 XMP、BigTIFF 或厂商私有评分字段。没有读到标准星级的照片仍可能带有相机私有标记。

`--min-stars` 只显示达到门槛的文件。无法读取的项目仍会写到标准错误流。`--json` 输出包含路径、星级、来源、状态和诊断信息的数组。

## RAW Pair

同一目录下，去掉扩展名后名称相同（忽略大小写），且 RAW 和 JPEG 各只有一张时，记为一组。不同目录的同名文件分开处理。发现多个候选会列为 `ambiguous`，由你判断。扫描时会跳过符号链接和 macOS 的 `._` 附属文件。请使用不含符号链接的实际路径。

命令行按名称核对，不打开照片。Python 接口还可以使用你提供的拍摄时间和相机信息。如果两边已知的信息冲突，结果会标为 `conflict`。

```python
from raw_pair import check_pairs

report = check_pairs("DCIM", recursive=True)
print(report["summary"])
```

`--json` 返回 `summary`、`groups` 和 `errors`。`--issues-only` 隐藏正常配对的明细，保留完整统计。结果只反映扫描范围内的文件名，无法证明两张照片内容一致。检查存储卡备份时，请另行核对文件内容。

| 退出码 | Photo Ratings | RAW Pair |
| --- | --- | --- |
| `0` | 扫描完成 | 没有配对问题，也可能未找到支持的文件 |
| `1` | 有文件不支持或读取失败 | 缺片、重名或信息冲突 |
| `2` | 命令参数错误 | 参数错误或扫描不完整 |

## 测试与反馈

运行 `python3 -B -m unittest discover -v`。测试在临时目录生成文件名和元数据，不需要真实照片。欢迎[提交问题](https://github.com/SJ-Sortly/Sortly-Vision/issues)。请使用虚构文件名和可复现步骤，避免附带客户照片、私人路径或 GPS 信息。

本仓库采用 [MIT 许可证](LICENSE)。公开内容包括这两个工具、测试和文档。完整的 Sortly Vision 桌面应用、调色引擎与实验模型不在本仓库中。
