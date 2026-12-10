"""eda-design：原理图设计求解器（solver）与仿真（simulate）。

分层约定：
- solver/simulate 是纯函数，不依赖 EDA；
- EDA 读写只发生在 CLI / 适配层，且写走 easyeda CLI 单一入口。
"""

__version__ = "0.11.0"
