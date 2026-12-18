"""Оценка ретривера Neoflex: пересчёт сохранённой выдачи или новый поиск."""

import argparse
import asyncio
import csv
import json
import os
import shutil
from collections import defaultdict
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from evaluate.metrics import calculate_metrics, summarize_metrics

if TYPE_CHECKING:
    from app.rag.vector_store_reader import VectorStoreReader

EVALUATION_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = EVALUATION_DIR.parent
REFERENCE = EVALUATION_DIR / "results" / "ranking.json"
CUTOFFS = (1, 3, 5, 10)
MODES = ("all", "filter", "history", "project_only")
GROUPS = ("total", "T", "P", "F", "D")
TOP_K = 10
MLOPS_TOPIC = 9


def build_requests(questions: list[dict]) -> list[dict]:
    """
    Формирует те же режимы поиска, что и в исходном эксперименте.

    :param questions: Записи из queries.json.
    :return: Запросы со строкой поиска и ручными фильтрами.
    """
    requests = []
    for question in questions:
        query, question_id = question["query"].strip(), question["id"]
        types = question["types"]
        requests.append(dict(id=question_id, mode="all", query=query, types=[]))
        requests.append(dict(id=question_id, mode="filter", query=query, types=types))
        if question["topic"] == MLOPS_TOPIC:
            requests.append(dict(id=question_id, mode="project_only", query=query, types=["project"]))
        if previous := question["previous"].strip():
            requests.append(dict(id=question_id, mode="history", query=f"{previous} {query}", types=types))
    return requests


async def retrieve(reader: "VectorStoreReader", requests: list[dict]) -> list[dict]:
    """
    Выполняет поиск напрямую через ретривер проекта, без генератора.

    :param reader: VectorStoreReader из Neoflex.
    :param requests: Исходный набор поисковых запросов.
    :return: Списки node_id в порядке выдачи и признак повторного поиска.
    """
    runs = []
    for request in requests:
        query, types = request["query"], request["types"]
        documents = await reader.asimilarity_search(query, k=TOP_K, doc_types=types)
        fallback = bool(types and not documents)
        if fallback:
            documents = await reader.asimilarity_search(query, k=TOP_K)
        runs.append(dict(request, fallback=fallback, hits=[doc.metadata["node_id"] for doc in documents]))
    return runs


def search_live(index: Path, requests: list[dict], meta: dict) -> dict:
    """
    Запускает текущий ретривер на временной копии индекса.

    :param index: Каталог data/chroma проекта.
    :param requests: Запросы для оценки.
    :param meta: Метаданные сохранённого эксперимента.
    :return: Новая выдача с фактическими версиями пакетов.
    :raises ValueError: Если индекс отсутствует или не соответствует qrels.
    """
    if not (index / "chroma.sqlite3").is_file():
        raise ValueError(f"Не найден индекс Chroma: {index}")
    # Оценка не должна скачивать модель или обращаться к API.
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", ANONYMIZED_TELEMETRY="False")
    from app.rag.vector_store_reader import VectorStoreReader
    from lib.config import CommonSettings
    from lib.vector_store import build_chroma_store

    with TemporaryDirectory() as directory:
        copy = shutil.copytree(index, Path(directory) / "chroma")
        settings = CommonSettings(
            _env_file=None, persist_dir=str(copy), collection_name="neoflex",
            embedding_device="cpu", embedding_model=meta["model"],
        )
        store = build_chroma_store(settings)
        try:
            records = store.get(include=["metadatas", "documents"])
            corpus = {
                row["node_id"]: (row["source"], row["doc_type"], row.get("title"), body)
                for row, body in zip(records["metadatas"], records["documents"], strict=True)
            }
            serialized = json.dumps(corpus, sort_keys=True, ensure_ascii=False).encode("utf-8")
            if len(corpus) != len(records["ids"]) or sha256(serialized).hexdigest() != meta["corpus_sha256"]:
                raise ValueError("Индекс изменился: разметка qrels относится к другому снимку корпуса.")
            runs = asyncio.run(retrieve(VectorStoreReader(store), requests))
        finally:
            # Освобождаем SQLite перед удалением временной папки на Windows.
            close = getattr(store._client, "close", None)
            if close is not None:
                close()
    versions = {package: version(package) for package in meta["versions"]}
    return {"meta": dict(meta, versions=versions), "runs": runs}


def evaluate(
    questions: list[dict], requests: list[dict], labels: dict, runs: list[dict],
) -> tuple[list[dict], list[dict]]:
    """
    Считает метрики по запросам и сводки по режимам и типам вопросов.

    :param questions: Связь между идентификаторами запросов и темами.
    :param requests: Ожидаемые режимы и параметры поиска.
    :param labels: Разметка по темам из qrels.json.
    :param runs: Полученная выдача для каждого запроса.
    :return: Детальные метрики и сводные строки.
    :raises ValueError: Если выдача неполная или есть неразмеченные чанки.
    """
    expected = {(row["id"], row["mode"]): row for row in requests}
    if len(expected) != len(requests):
        raise ValueError("Идентификаторы вопросов должны быть уникальными.")
    topics = {row["id"]: str(row["topic"]) for row in questions}
    metrics, groups = [], defaultdict(list)
    for result in runs:
        question_id, mode = result["id"], result["mode"]
        request = expected.pop((question_id, mode), None)
        if not request or any(result[key] != value for key, value in request.items()):
            raise ValueError(f"Выдача не совпадает с запросом {question_id}/{mode}.")
        hits = result["hits"]
        if len(hits) > TOP_K or len(set(hits)) != len(hits):
            raise ValueError(f"Неверное число чанков или повторы: {question_id}/{mode}.")
        topic = labels[topics[question_id]]
        unjudged = set(hits).difference(topic["positive"], topic["negative"])
        if unjudged:
            raise ValueError(f"Нужно разметить новые чанки для {question_id}/{mode}: {sorted(unjudged)}.")
        group = question_id[0]
        for k in CUTOFFS:
            row = dict(id=question_id, group=group, mode=mode, query=result["query"], k=k)
            row.update(calculate_metrics(hits, topic, k))
            metrics.append(row)
            groups[mode, "total", k].append(row)
            groups[mode, group, k].append(row)
    if expected:
        raise ValueError(f"Отсутствуют результаты: {list(expected)}.")
    summary = [
        dict(mode=mode, group=group, k=k, **summarize_metrics(groups[mode, group, k]))
        for mode in MODES for group in GROUPS for k in CUTOFFS
        if (mode, group, k) in groups
    ]
    return metrics, summary


def save_csv(path: Path, rows: list[dict]) -> None:
    """
    Сохраняет таблицу с разделителем, подходящим для Excel.

    :param path: Путь выходного CSV.
    :param rows: Строки с одинаковыми полями.
    """
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), delimiter=";")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    """Запускает оценку из корня проекта и сохраняет результаты отдельно от эталона."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Заново запустить поиск по data/chroma")
    parser.add_argument("--out", type=Path, required=True, help="Новая папка для результатов")
    args = parser.parse_args()
    index, output = (PROJECT_ROOT / "data" / "chroma").resolve(), args.out.resolve()
    if output.exists() or output == index or index in output.parents:
        parser.error("--out должен указывать на новую папку вне индекса.")

    raw_queries = (EVALUATION_DIR / "data" / "queries.json").read_bytes()
    questions = json.loads(raw_queries)
    qrels = json.loads((EVALUATION_DIR / "data" / "qrels.json").read_text(encoding="utf-8"))
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    meta = reference["meta"]
    if sha256(raw_queries).hexdigest() != meta["questions_sha256"] or qrels["corpus_sha256"] != meta["corpus_sha256"]:
        raise ValueError("Файлы вопросов, разметки и эталонной выдачи относятся к разным версиям.")

    requests = build_requests(questions)
    actual = search_live(index, requests, meta) if args.live else reference
    output.mkdir(parents=True)
    (output / "ranking.json").write_text(json.dumps(actual, ensure_ascii=False, indent=2), encoding="utf-8")
    metrics, summary = evaluate(questions, requests, qrels["topics"], actual["runs"])
    save_csv(output / "metrics.csv", metrics)
    save_csv(output / "summary.csv", summary)
    for row in summary:
        if row["group"] == "total" and row["k"] == TOP_K:
            print(f"{row['mode']:13} hit={row['hits']}/{row['n']}  MRR@10={row['mrr']:.3f}")

    old = {(row["id"], row["mode"]): row["hits"] for row in reference["runs"]}
    changed = [
        dict(id=row["id"], mode=row["mode"], expected=old[row["id"], row["mode"]], actual=row["hits"])
        for row in actual["runs"] if old[row["id"], row["mode"]] != row["hits"]
    ]
    verification = {
        "searches": len(actual["runs"]),
        "positions": sum(len(row["hits"]) for row in actual["runs"]),
        "changed_rankings": len(changed),
        "changes": changed,
    }
    (output / "verification.json").write_text(json.dumps(verification, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Выдач: {verification['searches']}, позиций: {verification['positions']}, изменилось: {len(changed)}.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ImportError) as error:
        raise SystemExit(str(error)) from error
