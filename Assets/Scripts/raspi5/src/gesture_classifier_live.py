"""Reconhecimento ao vivo: lê os 21 pontos da HuskyLens 2 e classifica o gesto com o modelo treinado.

A cada leitura:
    1. lê os 21 pontos da mão (x, y em pixels), igual ao huskylens_landmark_collect.py;
    2. normaliza pela palma, igual à seção 2.1 do notebook: o pulso vira a origem e
       tudo é dividido pelo tamanho da palma (pulso -> base do dedo médio);
    3. padroniza com o mesmo scaler do treino (StandardScaler, z-score);
    4. prevê o gesto com gesture_classifier.joblib;
    5. estabiliza com uma votação entre as últimas previsões e publica o nome do
       gesto (ok, open_90, ...) no broker MQTT.

Na Raspberry, na raiz de myo-guess:
    .venv/bin/python src/gesture_classifier_live.py                 # publica no broker padrão
    .venv/bin/python src/gesture_classifier_live.py --sem-mqtt      # só mostra no terminal
    .venv/bin/python src/gesture_classifier_live.py --broker 10.42.0.147 --janela 7

O modelo fica em models/gesture_classifier.joblib (copiado de
Assets/Scripts/ml/models/ do notebook). Ctrl+C encerra.
"""

import argparse
import math
import signal
import threading
from collections import Counter, deque
from pathlib import Path

import joblib

from huskylens_landmark_logger import INTERVAL, PROJECT_DIR, STARTUP_DELAY

# Raspberry: myo-guess/models/. Notebook: Assets/Scripts/ml/models/.
MODEL_CANDIDATES = [
    PROJECT_DIR / "models" / "gesture_classifier.joblib",
    PROJECT_DIR.parent / "ml" / "models" / "gesture_classifier.joblib",
]

MQTT_BROKER = "10.42.0.147"
MQTT_PORT = 1883
MQTT_TOPIC = "myo/gesture/ml/label"

NO_HAND = "none"  # publicado quando nenhuma mão é detectada
WINDOW = 5        # previsões usadas na votação que estabiliza o gesto


def find_model(path=None):
    """Caminho do modelo: o informado em --modelo ou o primeiro que existir."""
    if path:
        return Path(path)
    for candidate in MODEL_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Modelo não encontrado. Copie gesture_classifier.joblib para "
        f"{MODEL_CANDIDATES[0]} ou use --modelo."
    )


def normalize_hand(hand, feature_cols):
    """Normalização por amostra, igual à seção 2.1 do notebook.

    O pulso vira a origem (0, 0) e todos os pontos são divididos pelo tamanho
    da palma (distância do pulso até a base do dedo médio). Devolve os valores
    na mesma ordem de feature_cols, ou None se a palma tiver tamanho zero.
    """
    wrist_x = hand.wrist_x
    wrist_y = hand.wrist_y

    # Palm size: wrist -> base of the middle finger (barely changes when the fingers bend)
    palm_size = math.hypot(hand.middle_finger_mcp_x - wrist_x, hand.middle_finger_mcp_y - wrist_y)
    if palm_size == 0:
        return None

    values = []
    for col in feature_cols:  # wrist_x, wrist_y, thumb_cmc_x, ...
        origin = wrist_x if col.endswith("_x") else wrist_y
        values.append((getattr(hand, col) - origin) / palm_size)
    return values


def connect_mqtt(broker, port):
    import paho.mqtt.client as mqtt

    connected = threading.Event()

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"Conexão recusada: {reason_code}", flush=True)
            return
        connected.set()
        print("Conectado ao broker MQTT.", flush=True)

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id="myo-guess-raspberry-ml",
        protocol=mqtt.MQTTv311,
    )
    client.on_connect = on_connect
    client.reconnect_delay_set(min_delay=1, max_delay=10)
    client.will_set(MQTT_TOPIC, payload=NO_HAND, qos=1, retain=True)

    print(f"Conectando ao broker {broker}:{port}...", flush=True)
    try:
        client.connect(broker, port, 60)
    except OSError as error:
        # Sem broker o reconhecimento continua, só não publica
        print(f"Broker indisponível ({error}). Seguindo só no terminal.", flush=True)
        return None
    client.loop_start()

    if not connected.wait(timeout=10):
        print("O broker não confirmou a conexão. Seguindo só no terminal.", flush=True)
        client.loop_stop()
        return None
    return client


def main():
    parser = argparse.ArgumentParser(description="Classifica o gesto ao vivo com o modelo treinado.")
    parser.add_argument("--modelo", help="caminho do gesture_classifier.joblib")
    parser.add_argument("--broker", default=MQTT_BROKER, help=f"IP do broker (padrão {MQTT_BROKER})")
    parser.add_argument("--janela", type=int, default=WINDOW,
                        help=f"previsões na votação que estabiliza o gesto (padrão {WINDOW})")
    parser.add_argument("--sem-mqtt", action="store_true", help="não publica, só mostra no terminal")
    args = parser.parse_args()

    # Modelo, scaler e a ordem das colunas usados no treino
    model_path = find_model(args.modelo)
    saved = joblib.load(model_path)

    # O modelo precisa ter sido treinado com a normalização pela palma (notebook, seção 2.1)
    if "hand_normalization" not in saved:
        raise SystemExit(
            f"{model_path} foi treinado sem a normalização pela palma (modelo antigo).\n"
            "Rode o notebook train_gesture_classifier.ipynb e copie o novo gesture_classifier.joblib."
        )

    model = saved["model"]
    scaler = saved["scaler"]
    feature_cols = saved["feature_cols"]  # wrist_x, wrist_y, thumb_cmc_x, ...
    print(f"Modelo: {saved['model_name']} ({model_path})", flush=True)
    if "cv_f1_macro_mean" in saved:
        print(f"F1 macro na validação cruzada: {saved['cv_f1_macro_mean']:.3f} ± {saved['cv_f1_macro_std']:.3f}", flush=True)
    print(f"Gestos: {', '.join(map(str, model.classes_))}", flush=True)

    client = None if args.sem_mqtt else connect_mqtt(args.broker, MQTT_PORT)

    # A biblioteca da HuskyLens usa "except:" nas leituras I²C, o que engole o
    # KeyboardInterrupt do Ctrl+C. Em vez de deixar o Ctrl+C virar exceção, ele
    # só marca "stop" e o laço termina na próxima volta.
    stop = threading.Event()

    def request_stop(signum, frame):
        stop.set()

    signal.signal(signal.SIGINT, request_stop)   # Ctrl+C
    signal.signal(signal.SIGTERM, request_stop)  # kill / timeout

    from dfrobot_huskylensv2 import HuskylensV2_I2C, ALGORITHM_HAND_RECOGNITION

    huskylens = HuskylensV2_I2C()
    huskylens.knock()
    huskylens.switchAlgorithm(ALGORITHM_HAND_RECOGNITION)

    print(f"Aguardando {STARTUP_DELAY} s para a câmera carregar o algoritmo...", flush=True)
    stop.wait(STARTUP_DELAY)  # like time.sleep, but Ctrl+C ends it right away
    if not stop.is_set():
        print("Reconhecimento iniciado. Ctrl+C para encerrar.\n", flush=True)

    recent = deque(maxlen=args.janela)  # últimas previsões
    current = None                      # último gesto publicado

    try:
        while not stop.is_set():
            gesture = NO_HAND
            status = "sem mão"

            try:
                huskylens.getResult(ALGORITHM_HAND_RECOGNITION)

                if huskylens.available(ALGORITHM_HAND_RECOGNITION):
                    hand = huskylens.getCachedCenterResult(ALGORITHM_HAND_RECOGNITION)

                    # 1. Normalização pela palma  2. mesmo scaler do treino  3. previsão
                    values = normalize_hand(hand, feature_cols)
                    if values is None:
                        status = "palma inválida"
                    else:
                        features = scaler.transform([values])
                        prediction = str(model.predict(features)[0])
                        status = f"leitura {prediction:<11}"

                        # Confiança da previsão, quando o modelo informa probabilidades
                        if hasattr(model, "predict_proba"):
                            status += f" {model.predict_proba(features)[0].max():4.0%}"

                        # Votação: o gesto mais frequente nas últimas previsões
                        recent.append(prediction)
                        gesture = Counter(recent).most_common(1)[0][0]
                else:
                    recent.clear()

            except OSError as error:
                recent.clear()
                print(f"\nErro de comunicação I²C: {error}", flush=True)

            # Linha atualizada a cada leitura: gesto estável e a leitura instantânea
            print(f"\rGesto: {gesture:<11} | {status:<22}", end="", flush=True)

            # Publica só quando o gesto muda (retain: quem conectar depois recebe o atual)
            if gesture != current:
                current = gesture
                if client is not None:
                    client.publish(MQTT_TOPIC, payload=gesture, qos=1, retain=True)

            stop.wait(INTERVAL)  # pause between readings; returns at once on Ctrl+C

        print("\nEncerrando...", flush=True)
    finally:
        if client is not None:
            client.publish(MQTT_TOPIC, payload=NO_HAND, qos=1, retain=True).wait_for_publish(timeout=2)
            client.disconnect()
            client.loop_stop()


if __name__ == "__main__":
    main()
