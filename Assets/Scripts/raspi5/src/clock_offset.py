"""Mede quanto os relógios do Quest e da Raspberry estão adiantados em relação ao notebook.

No notebook, com o Quest no ADB (cabo ou Wi-Fi) e a Raspberry acessível por SSH:
    python3 src/clock_offset.py
    python3 src/clock_offset.py --pi raspi5labtel@10.42.0.1 --adb /caminho/para/adb

Rode antes e depois da coleta. O valor "--offset-ms" do final é o que vai no
sync_training_huskylens.py (relógio do Quest menos o da Raspberry). Cada leitura
pede a hora ao aparelho e compara com o meio do tempo de ida e volta; fica a de
menor ida e volta, então o erro é no máximo metade dela.
"""

import argparse
import glob
import os
import shutil
import subprocess
import time

ROUNDS = 10
PI_HOST = "raspi5labtel@10.42.0.1"

# A primeira opção que devolver um número é usada.
QUEST_COMMANDS = ["date +%s.%N", "echo $EPOCHREALTIME"]
PI_COMMANDS = ["date +%s.%N"]


def find_adb():
    """adb do PATH ou, se não houver, o que vem com o Unity Hub."""
    found = shutil.which("adb")
    if found:
        return found
    pattern = os.path.expanduser(
        "~/Unity/Hub/Editor/*/Editor/Data/PlaybackEngines/AndroidPlayer/SDK/platform-tools/adb")
    candidates = sorted(glob.glob(pattern))
    return candidates[-1] if candidates else "adb"


def remote_time(prefix, command):
    """Hora do aparelho em segundos e o instante local de envio e resposta."""
    before = time.time()
    result = subprocess.run(prefix + [command], capture_output=True, text=True, timeout=20)
    after = time.time()
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"código de saída {result.returncode}")
    return float(result.stdout.strip()), before, after


def measure(prefix, commands):
    """(desvio em ms, ida e volta em ms) da leitura mais rápida."""
    errors = []
    for command in commands:
        try:
            remote_time(prefix, command)  # abre a conexão; não entra na conta
        except (ValueError, RuntimeError, subprocess.TimeoutExpired, OSError) as error:
            errors.append(f"{command!r}: {error}")
            continue
        best = None
        for _ in range(ROUNDS):
            remote, before, after = remote_time(prefix, command)
            sample = ((remote - (before + after) / 2) * 1000, (after - before) * 1000)
            if best is None or sample[1] < best[1]:
                best = sample
        return best
    raise RuntimeError("; ".join(errors))


def report(name, prefix, commands):
    try:
        offset, rtt = measure(prefix, commands)
    except (ValueError, RuntimeError, subprocess.TimeoutExpired, OSError) as error:
        print(f"{name:<10} sem leitura: {error}")
        return None
    print(f"{name:<10} {offset:+9.1f} ms em relação ao notebook (ida e volta {rtt:.0f} ms)")
    return offset


def main():
    parser = argparse.ArgumentParser(description="Diferença de relógio do Quest e da Raspberry.")
    parser.add_argument("--pi", default=PI_HOST, help=f"usuário@IP da Raspberry (padrão {PI_HOST})")
    parser.add_argument("--adb", default=None, help="caminho do adb (padrão: PATH ou o do Unity Hub)")
    args = parser.parse_args()

    # Reaproveita uma única conexão SSH em todas as leituras (senha só na primeira).
    ssh = ["ssh", "-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/myo-guess-%C",
           "-o", "ControlPersist=60", "-o", "ConnectTimeout=5", args.pi]
    quest = report("Quest", [args.adb or find_adb(), "shell"], QUEST_COMMANDS)
    pi = report("Raspberry", ssh, PI_COMMANDS)

    if quest is not None and pi is not None:
        print(f"\nUse no sync: --offset-ms {quest - pi:.0f}")


if __name__ == "__main__":
    main()
