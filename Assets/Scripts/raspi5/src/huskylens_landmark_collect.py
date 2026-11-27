"""Coleta guiada: grava os 21 pontos da HuskyLens 2 com o nome do gesto.

Igual ao huskylens_landmark_logger.py, mas percorre uma sequência de gestos
(ok, ok_90, open, open_90, ...) e grava cada um por alguns segundos, com
uma coluna "label" dizendo qual gesto estava sendo feito.

Na Raspberry, na raiz de myo-guess:
    .venv/bin/python src/huskylens_landmark_collect.py                 # data/001.csv, 002.csv, ...
    .venv/bin/python src/huskylens_landmark_collect.py joao.csv        # data/joao.csv
    .venv/bin/python src/huskylens_landmark_collect.py --duracao 8 --preparo 4

Antes de cada gesto há uma contagem regressiva (--preparo) para posicionar
a mão; depois o gesto é gravado por --duracao segundos. Ctrl+C interrompe e
mantém o que já foi gravado.
"""

import argparse
import csv
import time

from huskylens_landmark_logger import DATA_DIR, HEADER, INTERVAL, POINTS, STARTUP_DELAY, output_path

GESTURES = ["ok", "open", "pointer", "rest", "rock", "tripod"]

# Cada gesto de frente e depois girado 90 graus: ok, ok_90, open, open_90, ...
LABELS = [label for gesture in GESTURES for label in (gesture, f"{gesture}_90")]

DURATION = 5   # segundos de gravação por gesto
PREPARE = 3    # segundos para posicionar a mão antes de cada gesto


def next_name():
    """Próximo número livre em data/: 001.csv, 002.csv, ..."""
    numbers = [int(path.stem) for path in DATA_DIR.glob("*.csv") if path.stem.isdigit()]
    return f"{max(numbers, default=0) + 1:03d}.csv"


def describe(label):
    gesture, _, angle = label.partition("_")
    return f"{gesture.upper()} girado 90°" if angle else f"{gesture.upper()} de frente"


def countdown(seconds, message):
    for remaining in range(seconds, 0, -1):
        print(f"\r{message} em {remaining} s...  ", end="", flush=True)
        time.sleep(1)
    print("\r" + " " * (len(message) + 16) + "\r", end="")


def main():
    parser = argparse.ArgumentParser(description="Coleta guiada dos gestos em data/.")
    parser.add_argument("csv", nargs="?", help="nome do CSV; padrão: próximo número livre (001.csv, 002.csv, ...)")
    parser.add_argument("--duracao", type=float, default=DURATION,
                        help=f"segundos de gravação por gesto (padrão {DURATION})")
    parser.add_argument("--preparo", type=int, default=PREPARE,
                        help=f"segundos de contagem antes de cada gesto (padrão {PREPARE})")
    args = parser.parse_args()

    csv_path = output_path(args.csv or next_name())
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        file = csv_path.open("x", newline="")
    except FileExistsError:
        parser.error(f"{csv_path} já existe. Escolha outro nome para a coleta.")

    with file:
        from dfrobot_huskylensv2 import HuskylensV2_I2C, ALGORITHM_HAND_RECOGNITION

        huskylens = HuskylensV2_I2C()
        huskylens.knock()
        huskylens.switchAlgorithm(ALGORITHM_HAND_RECOGNITION)

        print(f"Aguardando {STARTUP_DELAY} s para a câmera carregar o algoritmo...")
        time.sleep(STARTUP_DELAY)

        writer = csv.writer(file)
        writer.writerow(["label"] + HEADER)
        print(f"Gravando em {csv_path.resolve()}.")
        print(f"Sequência: {', '.join(LABELS)} ({args.duracao:g} s cada). Ctrl+C para parar.\n")

        start = time.monotonic()
        counts = {}
        try:
            for index, label in enumerate(LABELS, 1):
                print(f"[{index}/{len(LABELS)}] Próximo: {describe(label)}")
                countdown(args.preparo, "Começa")
                print(f"\a>>> GRAVANDO {label}", flush=True)

                samples = 0
                end = time.monotonic() + args.duracao
                while time.monotonic() < end:
                    huskylens.getResult(ALGORITHM_HAND_RECOGNITION)

                    if huskylens.available(ALGORITHM_HAND_RECOGNITION):
                        hand = huskylens.getCachedCenterResult(ALGORITHM_HAND_RECOGNITION)

                        row = [label, round(time.monotonic() - start, 3), hand.ID]
                        for point in POINTS:
                            row += [getattr(hand, f"{point}_x"), getattr(hand, f"{point}_y")]

                        writer.writerow(row)
                        file.flush()  # garante que a linha já está no arquivo
                        samples += 1
                        print(f"\r    {samples} amostras | ID {hand.ID}  ", end="", flush=True)

                    time.sleep(INTERVAL)

                counts[label] = samples
                warning = "  <-- nenhuma mão detectada!" if samples == 0 else ""
                print(f"\r    {label}: {samples} amostras{warning}\n")
        except KeyboardInterrupt:
            print("\nInterrompido.")

        print(f"Fim. {sum(counts.values())} amostras em {csv_path}:")
        for label, samples in counts.items():
            print(f"    {label:<12} {samples}")


if __name__ == "__main__":
    main()
