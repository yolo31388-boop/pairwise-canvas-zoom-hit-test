# pairwise-canvas-zoom-hit-test

## 领域

应用开发

## 主题

无限画布缩放命中与重绘裁剪

## 说明

命中按逆变换坐标、惯性按手势中断、重绘按可视区裁剪。

## 目录

- `web/__init__.py`
- `web/canvaszoom.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_canvaszoom.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
