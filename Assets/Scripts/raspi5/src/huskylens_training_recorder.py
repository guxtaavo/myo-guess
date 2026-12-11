"""Grava a HuskyLens junto com o Treinamento do Quest, comandada pelo broker MQTT.

Na Raspberry, na raiz de myo-guess (deixe rodando durante as coletas):
    .venv/bin/python src/huskylens_training_recorder.py
    .venv/bin/python src/huskylens_training_recorder.py --broker 10.42.0.147

O Quest publica em myo/huskylens/cmd:
    prepare           ao abrir o Treinamento: ativa Hand Recognition e espera 5 s, sem gravar
    start user_0001   ao clicar em Iniciar: grava data/huskylens_user_0001.csv
    stop              ao terminar, voltar ao menu ou dar erro: fecha o arquivo

O estado vai para myo/huskylens/status (idle, preparing, ready, recording user_0001,
offline) e aparece na tela do Treinamento. Durante a gravação, um ping por segundo
em myo/clock/ping mede o relógio do Quest em relação ao da Raspberry; as medições
ficam em data/huskylens_user_0001_clock.csv e o sync_training_huskylens.py usa
esse arquivo sozinho. Encerre com Ctrl+C.
"""

import argparse
import csv
import queue
import re
import socket
import threading
import time

from huskylens_landmark_logger import DATA_DIR, HEADER, INTERVAL, POINTS, STARTUP_DELAY, utc_timestamp

MQTT_BROKER = "10.42.0.147"
MQTT_PORT = 1883
CMD_TOPIC = "myo/huskylens/cmd"
STATUS_TOPIC = "myo/huskylens/status"
PING_TOPIC = "myo/clock/ping"
PONG_TOPIC = "myo/clock/pong"

PING_INTERVAL = 1.0  # segundos entre pings de relógio durante a gravação
RETRY_INTERVAL = 1.0  # segundos até tentar de novo quando a câmera não responde
RECONNECT_AFTER = 3   # falhas seguidas até reinicializar a câmera
# A biblioteca da DFRobot lança ValueError quando a câmera não responde no I²C.
CAMERA_ERRORS = (OSError, ValueError)
SESSION_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")  # o nome da sessão vira nome de arquivo
CLOCK_HEADER = ["timestamp_utc", "offset_ms", "rtt_ms"]


def husky_path(session):
    return DATA_DIR / f"huskylens_{session}.csv"


def clock_path(session):
    return DATA_DIR / f"huskylens_{session}_clock.csv"


def open_csv(path, header):
    """Abre para acrescentar; o cabeçalho só entra em arquivo novo (o Quest pode reenviar start)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    file = path.open("a", newline="")
    writer = csv.writer(file)
    if new:
        writer.writerow(header)
        file.flush()
    return file, writer


class ClockProbe:
    """Pings pelo broker; o Quest responde com a hora dele. offset = Quest - Raspberry."""

    def __init__(self, client):
        self.client = client
        self.lock = threading.Lock()
        self.sent = {}
        self.counter = 0
        self.file = None
        self.writer = None

    def open(self, path):
        with self.lock:
            self.file, self.writer = open_csv(path, CLOCK_HEADER)
            self.sent.clear()

    def close(self):
        with self.lock:
            if self.file:
                self.file.close()
            self.file = self.writer = None

    def ping(self):
        with self.lock:
            self.counter += 1
            ping_id = str(self.counter)
            self.sent[ping_id] = time.time()
            for old in list(self.sent)[:-20]:  # pings sem resposta
                del self.sent[old]
        self.client.publish(PING_TOPIC, ping_id, qos=0)

    def on_pong(self, payload):
        received = time.time()
        try:
            ping_id, quest_ms = payload.split()
            quest_ms = float(quest_ms)
        except ValueError:
            return
        with self.lock:
            sent = self.sent.pop(ping_id, None)
            if sent is None or self.writer is None:
                return
            offset = quest_ms - (sent + received) / 2 * 1000
            self.writer.writerow([utc_timestamp(), f"{offset:.1f}", f"{(received - sent) * 1000:.1f}"])
            self.file.flush()


def main():
    parser = argparse.ArgumentParser(description="Grava a HuskyLens comandada pelo Treinamento do Quest.")
    parser.add_argument("--broker", default=MQTT_BROKER, help=f"IP do broker (padrão {MQTT_BROKER})")
    parser.add_argument("--port", type=int, default=MQTT_PORT, help=f"porta do broker (padrão {MQTT_PORT})")
    args = parser.parse_args()

    import paho.mqtt.client as mqtt

    commands = queue.Queue()
    status = {"text": "idle"}
    closing = threading.Event()
    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"myo-guess-huskylens-{socket.gethostname()}",
        protocol=mqtt.MQTTv311,
    )
    probe = ClockProbe(client)

    def set_status(text):
        status["text"] = text
        client.publish(STATUS_TOPIC, text, qos=1, retain=True)

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"Conexão recusada: {reason_code}", flush=True)
            return
        client.subscribe([(CMD_TOPIC, 1), (PONG_TOPIC, 0)])
        client.publish(STATUS_TOPIC, status["text"], qos=1, retain=True)
        print(f"Conectado ao broker {args.broker}:{args.port}. Aguardando o Quest.", flush=True)

    def on_disconnect(client, userdata, flags, reason_code, properties):
        if not closing.is_set():
            print(f"Broker desconectado ({reason_code}); tentando de novo...", flush=True)

    def on_message(client, userdata, message):
        payload = message.payload.decode("utf-8", errors="replace").strip()
        if message.topic == PONG_TOPIC:
            probe.on_pong(payload)
        elif message.topic == CMD_TOPIC:
            commands.put(payload)
        else:
            print(f"Mensagem ignorada em {message.topic}: {payload!r}", flush=True)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=5)
    client.will_set(STATUS_TOPIC, "offline", qos=1, retain=True)
    print(f"Conectando ao broker {args.broker}:{args.port}...", flush=True)
    client.connect_async(args.broker, args.port, keepalive=15)
    client.loop_start()

    from dfrobot_huskylensv2 import HuskylensV2_I2C, ALGORITHM_HAND_RECOGNITION

    huskylens = None
    session = None        # sessão gravando agora
    file = writer = None
    samples = 0
    started = 0.0         # time.monotonic() do início da gravação
    failures = 0          # leituras seguidas que falharam

    def prepare():
        nonlocal huskylens
        if huskylens is not None:
            return
        set_status("preparing")
        print("Ativando Hand Recognition...", flush=True)
        camera = HuskylensV2_I2C()
        camera.knock()
        camera.switchAlgorithm(ALGORITHM_HAND_RECOGNITION)
        time.sleep(STARTUP_DELAY)  # comandos que chegarem agora esperam na fila
        camera.getResult(ALGORITHM_HAND_RECOGNITION)  # só fica "pronta" se responder
        huskylens = camera
        print("HuskyLens pronta.", flush=True)

    def stop():
        nonlocal session, file, writer
        if session is None:
            return
        file.close()
        probe.close()
        print(f"Parado: {samples} amostras em {husky_path(session)}", flush=True)
        session, file, writer = None, None, None

    def start(name):
        nonlocal session, file, writer, samples, started, failures
        if name == session:
            return  # o Quest reenvia start ao reconectar
        stop()
        if huskylens is None:
            print("start antes de prepare: os primeiros 5 s ficam sem HuskyLens.", flush=True)
            try:
                prepare()
            except CAMERA_ERRORS as error:  # a gravação abre e o laço continua tentando
                print(f"Erro na HuskyLens: {error}", flush=True)
        file, writer = open_csv(husky_path(name), ["timestamp_utc"] + HEADER)
        probe.open(clock_path(name))
        session, samples, started, failures = name, 0, time.monotonic(), 0
        set_status(f"recording {name}" if huskylens is not None else "error")
        print(f"Gravando {name} em {husky_path(name)}", flush=True)

    def handle(command):
        action, _, argument = command.partition(" ")
        argument = argument.strip()
        try:
            if action == "prepare":
                stop()  # Treinamento aberto de novo: a sessão anterior acabou
                prepare()
                set_status("ready")
            elif action == "start" and SESSION_NAME.fullmatch(argument):
                start(argument)
            elif action == "stop":
                stop()
                set_status("ready" if huskylens is not None else "idle")
            else:
                print(f"Comando ignorado: {command!r}", flush=True)
        except CAMERA_ERRORS as error:  # câmera desconectada ou sem I²C
            print(f"Erro na HuskyLens: {error}", flush=True)
            set_status("error")

    next_read = next_ping = 0.0
    try:
        while True:
            wait = 0.5 if session is None else max(0.0, next_read - time.monotonic())
            try:
                handle(commands.get(timeout=wait))
                continue
            except queue.Empty:
                pass
            if session is None:
                continue

            now = time.monotonic()
            if now >= next_ping:
                probe.ping()
                next_ping = now + PING_INTERVAL
            try:
                if huskylens is None:
                    prepare()
                huskylens.getResult(ALGORITHM_HAND_RECOGNITION)
                # Instante em que a leitura chegou da câmera.
                read_utc = utc_timestamp()
                elapsed = round(time.monotonic() - started, 3)
                if huskylens.available(ALGORITHM_HAND_RECOGNITION):
                    hand = huskylens.getCachedCenterResult(ALGORITHM_HAND_RECOGNITION)
                    row = [read_utc, elapsed, hand.ID]
                    for point in POINTS:
                        row += [getattr(hand, f"{point}_x"), getattr(hand, f"{point}_y")]
                    writer.writerow(row)
                    file.flush()
                    samples += 1
                if failures or status["text"] != f"recording {session}":
                    print("HuskyLens respondendo; gravando.", flush=True)
                    set_status(f"recording {session}")
                    failures = 0
                next_read = time.monotonic() + INTERVAL
            except CAMERA_ERRORS as error:
                failures += 1
                print(f"Falha na HuskyLens ({failures}x): {error} Confira os cabos.", flush=True)
                set_status("error")
                if failures % RECONNECT_AFTER == 0:
                    huskylens = None  # reinicializa na próxima tentativa
                next_read = time.monotonic() + RETRY_INTERVAL
    except KeyboardInterrupt:
        print("\nEncerrando.", flush=True)
    finally:
        closing.set()
        stop()
        try:
            client.publish(STATUS_TOPIC, "offline", qos=1, retain=True).wait_for_publish(timeout=2)
        except RuntimeError:
            pass  # sem broker: o "offline" vem do testamento (will) quando a conexão cair
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
