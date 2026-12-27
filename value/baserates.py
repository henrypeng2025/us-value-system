"""同规模公司10年收入增长的历史分布，用来判断"市场默认的增长率，历史上有多大比例做到过"。

来源：Mauboussin & Callahan《The Base Rate Book》（Credit Suisse，2016），1950–2015年全球市值前1000的公司，
收入增速剔除了通胀，规模按2015年美元分组。这里只放公开研究里的统计数字。

原书只给各规模组的均值、中位数、标准差，没有各组的完整分布。所以这里把某规模组的增速
换算成"离本组中位数几个标准差"，再查全样本分布的形状，得到的是近似值。
"""
from __future__ import annotations

# 全样本10年实际复合增速分布：(区间下限%, 占比%)；最低一档 < −25，最高一档 > 45
_FULL_EDGES = [-25, -20, -15, -10, -5, 0, 5, 10, 15, 20, 25, 30, 35, 40, 45]
_FULL_SHARE = [0.0, 0.1, 0.3, 0.9, 3.2, 12.4, 34.2, 28.3, 11.6, 4.5, 2.0, 1.1, 0.6, 0.3, 0.2, 0.3]
_FULL_MEDIAN, _FULL_SD = 4.9, 8.0

# 起始收入（百万美元，2015年美元）上限 → (10年中位数%, 标准差%)
_SIZE = [(325, 9.8, 12.0), (700, 6.7, 7.0), (1250, 5.7, 7.0), (2000, 5.1, 6.6), (3000, 4.5, 6.0), (4500, 4.1, 5.7),
         (7000, 3.7, 6.0), (12000, 3.2, 6.0), (25000, 2.7, 6.1), (50000, 1.8, 6.1), (float("inf"), 1.1, 5.8)]


def size_class(real_revenue: float) -> tuple[float, float]:
    m = real_revenue / 1e6
    for cap, med, sd in _SIZE:
        if m <= cap:
            return med, sd
    return _SIZE[-1][1:]


def _full_survival(g: float) -> float:
    """全样本里10年实际增速 ≥ g% 的比例（区间内线性插值）。"""
    total = sum(_FULL_SHARE)
    lo, hi = _FULL_EDGES[0] - 10.0, _FULL_EDGES[-1] + 15.0      # 两头开口的区间给个宽度
    edges = [lo] + _FULL_EDGES + [hi]
    above = 0.0
    for i, share in enumerate(_FULL_SHARE):
        a, b = edges[i], edges[i + 1]
        if g <= a:
            above += share
        elif g < b:
            above += share * (b - g) / (b - a)
    return above / total


def prob_achieved(nominal_growth: float, revenue: float, cpi_factor: float, inflation: float = 0.025) -> float:
    """同规模公司里，10年名义收入复合增速达到 nominal_growth（0.05 = 5%）的历史比例（0到1）。"""
    real = ((1 + nominal_growth) / (1 + inflation) - 1) * 100
    med, sd = size_class(revenue / cpi_factor)
    z = (real - med) / sd
    return _full_survival(_FULL_MEDIAN + z * _FULL_SD)
