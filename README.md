# Muv-Luv 少女庭园 外置 RPA

对《Muv-Luv 少女庭园》做外置自动化，不修改、不注入游戏本体，只通过窗口截图与鼠标键盘操作驱动。

完整技术路线、实测环境与坐标体系见 [docs/README.md](docs/README.md)。

## 快速开始

```bash
uv run --no-project python src/mlgg.py geo --activate
uv run --no-project python src/mlgg.py selftest --activate
```
