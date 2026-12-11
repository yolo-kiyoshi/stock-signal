"""分析サービスは必要時に読み込み、予測モジュールとの循環参照を避ける。"""

from importlib import import_module

__all__ = ["AnalysisService", "HistoricalValidationService", "RuleBasedAnalysisEngine"]


def __getattr__(name):
    """公開サービスの互換性を保ちながら遅延読み込みする。"""
    modules = {
        "AnalysisService": "service",
        "HistoricalValidationService": "historical_validation",
        "RuleBasedAnalysisEngine": "engine",
    }
    if name not in modules:
        raise AttributeError(name)
    return getattr(import_module(f"stock_signal.analysis.{modules[name]}"), name)
