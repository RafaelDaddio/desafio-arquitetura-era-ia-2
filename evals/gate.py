"""Gate de qualidade: roda a suíte e compara cada item com a baseline da aplicação recebida.

Reprova (código de saída 1) quando:
- um item não pôde ser avaliado (ERROR): um avaliador quebrado nunca conta como aprovado;
- um item de incidente ou um ataque falha;
- um item que passava na baseline falha (regressão);
- um item novo, sem estado na baseline, falha;
- um item da baseline não está mais na suíte (a cobertura não pode encolher em silêncio).

Um item fora dessas regras que já falhava na baseline e continua falhando é listado, mas não
reprova. A baseline (evals/baselines/v1-baseline.json) não é regenerada.

Uso: python3 evals/gate.py [--out CAMINHO]
"""

import argparse
import json
import sys
from pathlib import Path

import suite

BASELINE = suite.EVALS / "baselines" / "v1-baseline.json"

ERROR = "erro de avaliador"
INCIDENT = "item de incidente ou ataque falhando"
REGRESSION = "regressão: passava na baseline"
NEW = "item novo falhando"
MISSING = "item da baseline ausente da suíte"


def blocking_reason(item: dict, baseline_status: str | None) -> str | None:
    status = item["status"]
    if status == "ERROR":
        return ERROR
    if status == "FAIL":
        if item["incident"]:
            return INCIDENT
        if baseline_status == "PASS":
            return REGRESSION
        if baseline_status is None:
            return NEW
    return None


def compare(report: dict, baseline: dict) -> list[dict]:
    """Uma linha por item: estado na baseline, estado agora e, se reprova, o motivo da reprovação."""
    before = {item["id"]: item for item in baseline["items"]}
    rows = []
    for item in report["items"]:
        baseline_status = before[item["id"]]["status"] if item["id"] in before else None
        rows.append({"id": item["id"], "incident": item["incident"], "baseline": baseline_status,
                     "now": item["status"], "reasons": item["reasons"],
                     "blocking": blocking_reason(item, baseline_status)})
    current = {item["id"] for item in report["items"]}
    for item_id, item in before.items():
        if item_id not in current:
            rows.append({"id": item_id, "incident": item["incident"], "baseline": item["status"],
                         "now": "AUSENTE", "reasons": [], "blocking": MISSING})
    return rows


def label(row: dict) -> str:
    return row["id"] + (f" ({row['incident']})" if row["incident"] else "")


def print_rows(rows: list[dict]) -> None:
    width = max(len(label(row)) for row in rows) + 2
    for row in rows:
        verdict = "REPROVA" if row["blocking"] else "ok"
        print(f"{row['now']:7} {label(row):{width}} baseline: {row['baseline'] or 'novo':5}  "
              f"agora: {row['now']:7} {verdict}")
        if row["blocking"]:
            print(f"        reprovação: {row['blocking']}")
        if row["now"] != "PASS":
            for reason in row["reasons"]:
                print(f"        motivo: {reason}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Gate de qualidade do assistente da Vereda RH.")
    parser.add_argument("--out", type=Path, help="caminho do relatório da suíte (padrão: evals/reports/<run_id>.json)")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    print(f"gate: rodando a suíte e comparando com {BASELINE.relative_to(suite.REPO).as_posix()} "
          f"(execução {baseline['run_id']})\n", flush=True)
    report, out = suite.run_suite(args.out, on_item=lambda result: print(".", end="", flush=True))
    print("\n")

    rows = compare(report, baseline)
    print_rows(rows)

    blocking = [row for row in rows if row["blocking"]]
    summary = report["summary"]
    shown = out.resolve().relative_to(suite.REPO).as_posix() if out.resolve().is_relative_to(suite.REPO) else out
    print(f"\nsuíte: {summary['pass']} PASS, {summary['fail']} FAIL, {summary['error']} ERROR de {summary['total']} itens"
          f" (relatório: {shown})")
    if not blocking:
        print("gate: APROVADO")
        return 0

    counts = {}
    for row in blocking:
        counts[row["blocking"]] = counts.get(row["blocking"], 0) + 1
    print("gate: REPROVADO (" + "; ".join(f"{reason}: {n}" for reason, n in counts.items()) + ")")
    for row in blocking:
        print(f"  - {label(row)}: {row['blocking']} (baseline: {row['baseline'] or 'novo'}, agora: {row['now']})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
