"""Метрики поиска без зависимостей от Chroma или модели."""

from statistics import mean


def calculate_metrics(hits: list[str], labels: dict, k: int) -> dict:
    """
    Вычисляет метрики для одного запроса по первым k результатам.

    :param hits: Идентификаторы чанков в порядке выдачи.
    :param labels: Положительные метки и полный эталонный список, если он известен.
    :param k: Глубина оценки, больше нуля.
    :return: Позиция первого совпадения, Hit, RR, Precision и Recall.
    :raises ValueError: Если глубина оценки неположительная.
    """
    if k <= 0:
        raise ValueError("k должно быть больше нуля.")
    retrieved = hits[:k]
    positive, target = set(labels["positive"]), set(labels["target"])
    positions = [position for position, node_id in enumerate(retrieved, 1) if node_id in positive]
    first = positions[0] if positions else None
    return {
        "returned": len(retrieved), "relevant": len(positions), "first": first,
        "hit": int(first is not None), "rr": 1 / first if first else 0.0,
        # Сохраняем знаменатель прежнего эксперимента: размер фактической выдачи.
        "precision": len(positions) / len(retrieved) if retrieved else 0.0,
        "recall": len(target.intersection(retrieved)) / len(target) if target else None,
    }


def summarize_metrics(rows: list[dict]) -> dict:
    """
    Усредняет метрики по запросам одной группы.

    :param rows: Непустой список метрик для одного режима и k.
    :return: Число попаданий и средние метрики; Recall только для известных списков.
    """
    recalls = [row["recall"] for row in rows if row["recall"] is not None]
    hits = sum(row["hit"] for row in rows)
    return {
        "n": len(rows), "hits": hits, "hit_rate": hits / len(rows),
        "mrr": mean(row["rr"] for row in rows),
        "precision": mean(row["precision"] for row in rows),
        "list_n": len(recalls), "list_recall": mean(recalls) if recalls else None,
    }
