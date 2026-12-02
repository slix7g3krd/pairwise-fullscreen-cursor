# pairwise-fullscreen-cursor

## 领域

应用开发

## 主题

全屏光标与快捷键

## 说明

光标按微动唤醒、退出按强制恢复、切换按状态机。

## 目录

- `desktop/__init__.py`
- `desktop/fullcursor.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_fullcursor.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
