"""Junta uma gravação da HuskyLens com o treino do Quest pelo timestamp_utc.

No notebook, dentro de Assets/Scripts/raspi5/ (só usa a biblioteca padrão):
    python3 src/sync_training_huskylens.py ../ml/data/usability_test_yago/user_0005/user_0005.csv
    python3 src/sync_training_huskylens.py treino.csv ../ml/data/huskylens_20261211_140000_000000.csv --offset-ms 103

Sem o CSV da HuskyLens, usa huskylens_<nome do treino>.csv (gravado pelo
huskylens_training_recorder.py) na pasta do treino ou, se não estiver lá, em ml/data/.

Cada linha da HuskyLens recebe o estado do treino naquele instante: a última
linha do Quest com horário menor ou igual ao dela. Linhas fora do treino (antes
da primeira ou depois da última linha do Quest, ou num buraco do Quest maior que
--tolerancia, como uma pausa do app) ficam de fora.

O resultado tem o formato da coleta guiada (coluna label + colunas da HuskyLens),
então o plotter e os notebooks de ml/ leem o arquivo normalmente, com as colunas
do treino no final. Sem -o, grava <nome do treino>_husky.csv na mesma pasta do
CSV da HuskyLens e substitui o arquivo de uma execução anterior.

O offset corrige a diferença entre os relógios: é somado ao horário da
HuskyLens (relógio do Quest menos relógio da Raspberry). Sem --offset-ms, vem do
huskylens_<sessão>_clock.csv gravado pelo recorder (mediana das medições com
menor ida e volta). Nas gravações do logger manual, meça com src/clock_offset.py.
"""

import argparse
import bisect
import csv
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "ml" / "data"

TOLERANCE = 0.3  # segundos: maior buraco aceito entre linhas do Quest (são ~0,1 s)

# Nome do gesto no CSV do Quest (GestureType) -> rótulo das coletas da HuskyLens.
LABELS = {
    "OpenHand": "open",
    "Pointer": "pointer",
    "Rock": "rock",
    "Tripod": "tripod",
    "ThumbsUp": "ok",
    "Rest": "rest",
}

QUEST_COLUMNS = ["timestamp_utc", "ciclo", "etapa", "fase", "gesto_esperado", "gesto_reconhecido"]
TRAINING_COLUMNS = ["ciclo", "etapa", "fase", "gesto_esperado", "gesto_reconhecido_quest", "tempo_na_fase_s"]


def parse_utc(text):
    """'2026-12-11T14:03:07.123Z' -> datetime em UTC."""
    return datetime.fromisoformat(text.strip().replace("Z", "+00:00"))


def read_rows(path, required, what):
    with open(path, newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        missing = [c for c in required if c not in (reader.fieldnames or [])]
        if missing:
            sys.exit(f"{path}: {what} sem as colunas {', '.join(missing)}.")
        return reader.fieldnames, list(reader)


def read_training(path):
    """Linhas do treino em ordem de horário, cada uma com o início da sua fase."""
    _, rows = read_rows(path, QUEST_COLUMNS, "CSV de treino do Quest")
    if not rows:
        sys.exit(f"{path} não tem amostras.")
    for row in rows:
        row["t"] = parse_utc(row["timestamp_utc"])
    rows.sort(key=lambda row: row["t"])

    phase, phase_start = None, None
    for row in rows:
        key = (row["ciclo"], row["etapa"], row["fase"])
        if key != phase:
            phase, phase_start = key, row["t"]
        row["phase_start"] = phase_start
    return rows


def clock_offset_from(path, best=5):
    """Mediana das medições com menor ida e volta: (offset, maior ida e volta usada, total)."""
    with open(path, newline="", encoding="utf-8") as file:
        rows = sorted((float(r["rtt_ms"]), float(r["offset_ms"])) for r in csv.DictReader(file))
    if not rows:
        return None
    fastest = rows[:best]
    offsets = sorted(offset for _, offset in fastest)
    return offsets[len(offsets) // 2], fastest[-1][0], len(rows)


def default_husky(training_path):
    """huskylens_<sessão>.csv ao lado do treino; se não houver, em ml/data/."""
    name = f"huskylens_{Path(training_path).stem}.csv"
    beside = Path(training_path).with_name(name)
    return beside if beside.exists() else DATA_DIR / name


def describe_span(start, end):
    return f"{start:%H:%M:%S.%f}"[:-3] + " → " + f"{end:%H:%M:%S.%f}"[:-3] + \
        f" UTC ({(end - start).total_seconds():.1f} s)"


def main():
    parser = argparse.ArgumentParser(description="Rotula a gravação da HuskyLens com o treino do Quest.")
    parser.add_argument("treino", help="CSV de treino do Quest (user_0001.csv)")
    parser.add_argument("husky", nargs="?",
                        help="CSV da HuskyLens com timestamp_utc (padrão: huskylens_<nome do treino>.csv "
                             "na pasta do treino ou em ml/data/)")
    parser.add_argument("--offset-ms", type=float,
                        help="somado ao horário da HuskyLens: relógio do Quest menos o da Raspberry "
                             "(padrão: medido pelo recorder, senão 0)")
    parser.add_argument("--tolerancia", type=float, default=TOLERANCE,
                        help=f"maior buraco aceito entre linhas do Quest, em segundos (padrão {TOLERANCE})")
    parser.add_argument("-o", "--saida", help="CSV de saída; nomes relativos ficam em ml/data/ "
                                               "(padrão: ao lado do CSV da HuskyLens)")
    args = parser.parse_args()

    training = read_training(args.treino)
    husky_path = Path(args.husky) if args.husky else default_husky(args.treino)
    if not husky_path.exists():
        sys.exit(f"{husky_path} não existe. Copie o CSV da Raspberry ou informe o caminho.")
    husky_columns, husky_rows = read_rows(
        husky_path, ["timestamp_utc", "time_s", "gesture_id"],
        "CSV da HuskyLens (grave com a versão atual do huskylens_landmark_logger.py)")
    if not husky_rows:
        sys.exit(f"{husky_path} não tem amostras.")

    offset_ms = args.offset_ms
    clock_path = husky_path.with_name(husky_path.stem + "_clock.csv")
    if offset_ms is None and clock_path.exists():
        measured = clock_offset_from(clock_path)
        if measured:
            offset_ms, rtt, total = measured
            print(f"Relógio:   offset {offset_ms:+.1f} ms de {clock_path.name} "
                  f"({total} medições; usadas as de ida e volta até {rtt:.0f} ms)")
    if offset_ms is None:
        offset_ms = 0.0
        print(f"Relógio:   sem {clock_path.name}; usando offset 0 ms. Meça com src/clock_offset.py "
              "e informe --offset-ms.")

    if args.saida:
        output = Path(args.saida)
        output = output if output.is_absolute() else DATA_DIR / output
    else:
        output = husky_path.resolve().parent / f"{Path(args.treino).stem}_husky.csv"

    offset = timedelta(milliseconds=offset_ms)
    tolerance = timedelta(seconds=args.tolerancia)
    times = [row["t"] for row in training]

    labeled, before, outside = [], 0, 0
    for row in husky_rows:
        t = parse_utc(row["timestamp_utc"]) + offset
        index = bisect.bisect_right(times, t) - 1
        if index < 0:
            before += 1
            continue
        state = training[index]
        if t > times[-1] or t - state["t"] > tolerance:
            outside += 1
            continue
        labeled.append({
            "label": LABELS.get(state["gesto_esperado"], state["gesto_esperado"].lower()),
            **{c: row[c] for c in husky_columns},
            "ciclo": state["ciclo"],
            "etapa": state["etapa"],
            "fase": state["fase"],
            "gesto_esperado": state["gesto_esperado"],
            "gesto_reconhecido_quest": state["gesto_reconhecido"],
            "tempo_na_fase_s": f"{(t - state['phase_start']).total_seconds():.3f}",
        })

    husky_times = [parse_utc(row["timestamp_utc"]) + offset for row in husky_rows]
    print(f"Treino:    {describe_span(times[0], times[-1])}, {len(training)} linhas")
    print(f"HuskyLens: {describe_span(min(husky_times), max(husky_times))}, {len(husky_rows)} linhas"
          f" (offset {offset_ms:+.1f} ms)")
    print(f"Rotuladas: {len(labeled)} | antes do treino: {before} | depois ou em buracos: {outside}")

    if not labeled:
        sys.exit("Nenhuma linha da HuskyLens caiu dentro do treino. Confira se os arquivos são "
                 "da mesma sessão e se os relógios estão certos (--offset-ms).")

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["label"] + husky_columns + TRAINING_COLUMNS)
        writer.writeheader()
        writer.writerows(labeled)

    counts = Counter(row["label"] for row in labeled)
    print("Por rótulo: " + ", ".join(f"{label} {n}" for label, n in sorted(counts.items())))
    print(f"Salvo em {output}")


if __name__ == "__main__":
    main()
