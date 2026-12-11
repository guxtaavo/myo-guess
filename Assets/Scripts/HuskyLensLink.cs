using System;
using System.Globalization;
using System.Threading;
using System.Threading.Tasks;
using MQTTnet;
using MQTTnet.Client;
using MQTTnet.Protocol;
using UnityEngine;

namespace MyoGuess.Training
{
    // Avisa a Raspberry da HuskyLens pelo broker MQTT do notebook (huskylens_training_recorder.py):
    // "prepare" ao abrir o Treinamento, "start <sessão>" ao iniciar e "stop" ao terminar.
    // Também responde aos pings de relógio da Raspberry, usados para alinhar os CSVs depois.
    public sealed class HuskyLensLink : IDisposable
    {
        public const string CommandTopic = "myo/huskylens/cmd";
        public const string StatusTopic = "myo/huskylens/status";
        public const string PingTopic = "myo/clock/ping";
        public const string PongTopic = "myo/clock/pong";

        private static readonly TimeSpan RetryInterval = TimeSpan.FromSeconds(2);

        private readonly IMqttClient client;
        private readonly MqttClientOptions options;
        private readonly string endpoint;
        private readonly CancellationTokenSource cancellation = new CancellationTokenSource();
        private readonly SemaphoreSlim sending = new SemaphoreSlim(1, 1);
        private readonly object gate = new object();
        // Último comando pedido; é reenviado a cada (re)conexão e quando a Raspberry reinicia.
        private string desiredCommand = "prepare";
        private string piStatus;
        private bool connected;
        private int statusVersion;
        private volatile bool closed;

        public HuskyLensLink(string host, int port)
        {
            endpoint = host + ":" + port.ToString(CultureInfo.InvariantCulture);
            client = new MqttFactory().CreateMqttClient();
            options = new MqttClientOptionsBuilder()
                .WithClientId("myo-guess-quest-" + Guid.NewGuid().ToString("N").Substring(0, 8))
                .WithTcpServer(host, port)
                .WithCleanSession()
                .WithKeepAlivePeriod(TimeSpan.FromSeconds(15))
                .WithTimeout(TimeSpan.FromSeconds(5))
                .Build();
            client.ApplicationMessageReceivedAsync += OnMessage;
            client.DisconnectedAsync += _ =>
            {
                SetConnected(false);
                return Task.CompletedTask;
            };
            // Fora da thread da Unity: continua respondendo mesmo com quadros lentos.
            Task.Run(KeepConnectedAsync);
        }

        // Muda quando a conexão ou o estado da Raspberry mudam, para a interface se atualizar.
        public int StatusVersion => Volatile.Read(ref statusVersion);

        public string Description
        {
            get
            {
                lock (gate)
                {
                    if (!connected) return "HuskyLens: sem conexão com o broker " + endpoint;
                    if (piStatus == null || piStatus == "offline") return "HuskyLens: Raspberry desligada";
                    if (piStatus == "ready") return "HuskyLens: pronta";
                    if (piStatus.StartsWith("recording", StringComparison.Ordinal)) return "HuskyLens: gravando";
                    if (piStatus == "error") return "HuskyLens: erro na câmera";
                    return "HuskyLens: preparando...";
                }
            }
        }

        public void StartRecording(string session) => Request("start " + session);
        public void StopRecording() => Request("stop");

        public void Dispose()
        {
            lock (gate) desiredCommand = "stop";
            cancellation.Cancel();
            // Envia o stop e desconecta sem segurar a troca de cena.
            Task.Run(async () =>
            {
                await SendDesiredAsync();
                await sending.WaitAsync();
                closed = true; // nenhum envio depois do stop
                sending.Release();
                try { await client.DisconnectAsync(); }
                catch (Exception) { /* já desconectado */ }
                client.Dispose();
            });
        }

        private void Request(string command)
        {
            lock (gate) desiredCommand = command;
            Task.Run(SendDesiredAsync);
        }

        // Sempre envia o comando mais recente, um por vez, então a ordem final é a pedida.
        private async Task SendDesiredAsync()
        {
            await sending.WaitAsync();
            try
            {
                if (closed || !client.IsConnected) return; // reenviado ao reconectar
                string command;
                lock (gate) command = desiredCommand;
                await client.PublishAsync(new MqttApplicationMessageBuilder()
                    .WithTopic(CommandTopic)
                    .WithPayload(command)
                    .WithQualityOfServiceLevel(MqttQualityOfServiceLevel.AtLeastOnce)
                    .Build(), CancellationToken.None);
            }
            catch (Exception exception)
            {
                Debug.LogWarning("[HuskyLens] Comando não enviado: " + exception.Message);
            }
            finally
            {
                sending.Release();
            }
        }

        private async Task KeepConnectedAsync()
        {
            CancellationToken token = cancellation.Token;
            bool warned = false;
            while (!token.IsCancellationRequested)
            {
                if (!client.IsConnected)
                {
                    try
                    {
                        await client.ConnectAsync(options, token);
                        await client.SubscribeAsync(new MqttFactory().CreateSubscribeOptionsBuilder()
                            .WithTopicFilter(f => f.WithTopic(StatusTopic)
                                .WithQualityOfServiceLevel(MqttQualityOfServiceLevel.AtLeastOnce))
                            .WithTopicFilter(f => f.WithTopic(PingTopic)
                                .WithQualityOfServiceLevel(MqttQualityOfServiceLevel.AtMostOnce))
                            .Build(), token);
                        SetConnected(true);
                        warned = false;
                        Debug.Log("[HuskyLens] Conectado ao broker " + endpoint);
                        await SendDesiredAsync();
                    }
                    catch (Exception exception) when (!token.IsCancellationRequested)
                    {
                        if (!warned)
                            Debug.LogWarning($"[HuskyLens] Broker {endpoint} indisponível: {exception.Message}. Tentando de novo.");
                        warned = true;
                    }
                }
                try { await Task.Delay(RetryInterval, token); }
                catch (OperationCanceledException) { break; }
            }
        }

        private Task OnMessage(MqttApplicationMessageReceivedEventArgs args)
        {
            string topic = args.ApplicationMessage.Topic;
            string payload = args.ApplicationMessage.ConvertPayloadToString() ?? string.Empty;
            if (topic == PingTopic)
            {
                // Hora do Quest na chegada do ping, no mesmo relógio do timestamp_utc do CSV.
                double nowMs = (DateTime.UtcNow - DateTime.UnixEpoch).TotalMilliseconds;
                // QoS 0 e sem esperar: responder rápido é o que dá precisão à medição.
                _ = client.PublishAsync(new MqttApplicationMessageBuilder()
                    .WithTopic(PongTopic)
                    .WithPayload(payload + " " + nowMs.ToString("F3", CultureInfo.InvariantCulture))
                    .WithQualityOfServiceLevel(MqttQualityOfServiceLevel.AtMostOnce)
                    .Build(), CancellationToken.None);
            }
            else if (topic == StatusTopic)
            {
                bool lostSession;
                lock (gate)
                {
                    piStatus = payload;
                    // A Raspberry reiniciou ou voltou ao início: repete o pedido atual.
                    lostSession = payload == "idle" && desiredCommand != "stop";
                }
                Interlocked.Increment(ref statusVersion);
                if (lostSession) Task.Run(SendDesiredAsync);
            }
            return Task.CompletedTask;
        }

        private void SetConnected(bool value)
        {
            lock (gate) connected = value;
            Interlocked.Increment(ref statusVersion);
        }
    }
}
