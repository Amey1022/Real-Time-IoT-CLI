/*
 * ============================================================
 *  ESP32 FreeRTOS – RTS + IoT Mini Project
 *  Sensor  : DHT11 (GPIO4)
 *  Cloud   : ThingSpeak (HTTP GET)
 *  CLI     : Python dashboard over USB Serial (115200)
 *
 *  LIBRARIES REQUIRED (Arduino IDE Library Manager):
 *    - DHT sensor library  by Adafruit
 *    - Adafruit Unified Sensor by Adafruit
 *
 *  FREERTOS TASKS:
 *    vSensorTask  – reads DHT11, pushes to queue        (Priority 3)
 *    vAlertTask   – monitors thresholds, sends alerts   (Priority 2)
 *    vCLITask     – parses commands from Python CLI     (Priority 3)
 *    vSendTask    – HTTP POST to ThingSpeak             (Priority 1)
 *
 *  THINGSPEAK FIELDS:
 *    Field 1 – Temperature (°C)
 *    Field 2 – Humidity (%)
 *    Field 3 – Alert Status (0 or 1)
 * ============================================================
 */

#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <DHT.h>

// ─── USER CONFIG ─────────────────────────────────────────────
#define WIFI_SSID         "YOUR_WIFI_SSID"
#define WIFI_PASS         "YOUR_WIFI_PASSWORD"
#define TS_WRITE_KEY      "YOUR_WRITE_API_KEY"

#define DHT_PIN           4           // GPIO4 – DATA pin of DHT11
#define DHT_TYPE          DHT11

#define DEFAULT_ALERT_TEMP    40.0f   // °C
#define DEFAULT_ALERT_HUMID   80.0f   // %
#define DEFAULT_INTERVAL_MS   15000   // 15 s  (ThingSpeak free-tier minimum)
// ─────────────────────────────────────────────────────────────

DHT dht(DHT_PIN, DHT_TYPE);

// ── Shared globals (always access under xDataMutex) ──────────
SemaphoreHandle_t xDataMutex;
volatile float    gTemperature      = 0.0f;
volatile float    gHumidity         = 0.0f;
volatile bool     gAlertActive      = false;
volatile int      gInterval         = DEFAULT_INTERVAL_MS;
volatile bool     gPaused           = false;
volatile int      gPushCount        = 0;
volatile float    gAlertTempThresh  = DEFAULT_ALERT_TEMP;
volatile float    gAlertHumidThresh = DEFAULT_ALERT_HUMID;

// ── Inter-task communication ──────────────────────────────────
QueueHandle_t xDataQueue;   // SensorTask  → SendTask
QueueHandle_t xCmdQueue;    // CLITask     → AlertTask

// ── Task handles (needed for vTaskSuspend / vTaskResume) ─────
TaskHandle_t xSensorTask;
TaskHandle_t xAlertTask;
TaskHandle_t xCLITask;
TaskHandle_t xSendTask;

// ── Structs ───────────────────────────────────────────────────
typedef struct {
    float temp;
    float humid;
} SensorData_t;

typedef struct {
    char  cmd[32];   // "ALERT_TEMP" | "ALERT_HUMID"
    float value;
} Command_t;


// =============================================================
//  TASK 1 – vSensorTask
//  Reads DHT11 every gInterval ms.
//  Validates the reading (DHT11 returns NaN on bad read).
//  Pushes valid data to xDataQueue and prints STATUS to Serial.
// =============================================================
void vSensorTask(void *pvParameters) {
    TickType_t xLastWake = xTaskGetTickCount();
    SensorData_t data;

    for (;;) {
        if (!gPaused) {
            float t = dht.readTemperature();
            float h = dht.readHumidity();

            if (!isnan(t) && !isnan(h)) {
                data.temp  = t;
                data.humid = h;

                if (xSemaphoreTake(xDataMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
                    gTemperature = t;
                    gHumidity    = h;
                    xSemaphoreGive(xDataMutex);
                }

                // Non-blocking send – discard if queue full
                xQueueSend(xDataQueue, &data, 0);

                Serial.printf("STATUS:vSensorTask,RUNNING,%.1f,%.1f,%d\r\n",
                              t, h, gPushCount);
            } else {
                Serial.println("STATUS:vSensorTask,READ_ERR,--,--,0");
            }
        } else {
            Serial.printf("STATUS:vSensorTask,PAUSED,%.1f,%.1f,%d\r\n",
                          gTemperature, gHumidity, gPushCount);
        }

        // Use vTaskDelayUntil for accurate periodic execution
        vTaskDelayUntil(&xLastWake, pdMS_TO_TICKS(gInterval));
    }
}


// =============================================================
//  TASK 2 – vAlertTask
//  Checks temperature and humidity against thresholds.
//  Consumes threshold-update commands from xCmdQueue.
//  Prints ALERT and STATUS lines to Serial every 2 s.
// =============================================================
void vAlertTask(void *pvParameters) {
    float tempThresh  = DEFAULT_ALERT_TEMP;
    float humidThresh = DEFAULT_ALERT_HUMID;

    for (;;) {
        // Drain all pending threshold commands
        Command_t cmd;
        while (xQueueReceive(xCmdQueue, &cmd, 0) == pdTRUE) {
            if (strcmp(cmd.cmd, "ALERT_TEMP") == 0) {
                tempThresh = cmd.value;
                if (xSemaphoreTake(xDataMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
                    gAlertTempThresh = tempThresh;
                    xSemaphoreGive(xDataMutex);
                }
            } else if (strcmp(cmd.cmd, "ALERT_HUMID") == 0) {
                humidThresh = cmd.value;
                if (xSemaphoreTake(xDataMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
                    gAlertHumidThresh = humidThresh;
                    xSemaphoreGive(xDataMutex);
                }
            }
        }

        bool tempAlert  = false;
        bool humidAlert = false;

        if (xSemaphoreTake(xDataMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
            tempAlert  = (gTemperature > tempThresh);
            humidAlert = (gHumidity    > humidThresh);
            gAlertActive = tempAlert || humidAlert;
            xSemaphoreGive(xDataMutex);
        }

        if (tempAlert) {
            Serial.printf("ALERT:TEMP_HIGH,%.1f,%.1f\r\n",
                          gTemperature, tempThresh);
        }
        if (humidAlert) {
            Serial.printf("ALERT:HUMID_HIGH,%.1f,%.1f\r\n",
                          gHumidity, humidThresh);
        }

        Serial.printf("STATUS:vAlertTask,%s,%.1f,%.1f\r\n",
                      gAlertActive ? "ALERT" : "READY",
                      tempThresh, humidThresh);

        vTaskDelay(pdMS_TO_TICKS(2000));
    }
}


// =============================================================
//  TASK 3 – vCLITask
//  Reads line-terminated commands from Serial (Python CLI).
//  Supported commands:
//    pause               – suspend vSensorTask
//    resume              – resume  vSensorTask
//    status              – force a STATUS print
//    interval <seconds>  – change read interval (min 15 s)
//    alert temp <value>  – update temperature threshold
//    alert humid <value> – update humidity threshold
//    help                – list commands
// =============================================================
void vCLITask(void *pvParameters) {
    char    buf[64];
    uint8_t idx = 0;
    memset(buf, 0, sizeof(buf));

    for (;;) {
        while (Serial.available()) {
            char c = (char)Serial.read();

            if (c == '\n' || c == '\r') {
                buf[idx] = '\0';

                if (idx > 0) {
                    // ── pause ──────────────────────────────
                    if (strcmp(buf, "pause") == 0) {
                        gPaused = true;
                        Serial.println("CMD_ACK:PAUSED");

                    // ── resume ─────────────────────────────
                    } else if (strcmp(buf, "resume") == 0) {
                        gPaused = false;
                        Serial.println("CMD_ACK:RESUMED");

                    // ── status ─────────────────────────────
                    } else if (strcmp(buf, "status") == 0) {
                        Serial.printf("STATUS:vSensorTask,RUNNING,%.1f,%.1f,%d\r\n",
                                      gTemperature, gHumidity, gPushCount);
                        Serial.printf("STATUS:vAlertTask,%s,%.1f,%.1f\r\n",
                                      gAlertActive ? "ALERT" : "READY",
                                      gAlertTempThresh, gAlertHumidThresh);
                        Serial.printf("WIFI:%s\r\n",
                                      WiFi.status() == WL_CONNECTED ? "CONNECTED" : "DISCONNECTED");

                    // ── interval <s> ───────────────────────
                    } else if (strncmp(buf, "interval ", 9) == 0) {
                        int s = atoi(buf + 9);
                        s = max(s, 15);   // enforce ThingSpeak minimum
                        gInterval = s * 1000;
                        Serial.printf("CMD_ACK:INTERVAL_%d\r\n", s);

                    // ── alert temp <v> ─────────────────────
                    } else if (strncmp(buf, "alert temp ", 11) == 0) {
                        Command_t cmd;
                        strcpy(cmd.cmd, "ALERT_TEMP");
                        cmd.value = atof(buf + 11);
                        xQueueSend(xCmdQueue, &cmd, pdMS_TO_TICKS(100));
                        Serial.printf("CMD_ACK:ALERT_TEMP_%.1f\r\n", cmd.value);

                    // ── alert humid <v> ────────────────────
                    } else if (strncmp(buf, "alert humid ", 12) == 0) {
                        Command_t cmd;
                        strcpy(cmd.cmd, "ALERT_HUMID");
                        cmd.value = atof(buf + 12);
                        xQueueSend(xCmdQueue, &cmd, pdMS_TO_TICKS(100));
                        Serial.printf("CMD_ACK:ALERT_HUMID_%.1f\r\n", cmd.value);

                    // ── help ───────────────────────────────
                    } else if (strcmp(buf, "help") == 0) {
                        Serial.println("CMDS:pause|resume|status|interval <s>|alert temp <v>|alert humid <v>");
                    }
                }

                idx = 0;
                memset(buf, 0, sizeof(buf));

            } else if (idx < 63) {
                buf[idx++] = c;
            }
        }

        vTaskDelay(pdMS_TO_TICKS(50));
    }
}


// =============================================================
//  TASK 4 – vSendTask
//  Blocks on xDataQueue.  When data arrives, HTTP-POSTs to
//  ThingSpeak.  Reconnects Wi-Fi automatically on disconnect.
// =============================================================
void vSendTask(void *pvParameters) {
    SensorData_t data;

    for (;;) {
        // Block indefinitely until Sensor task enqueues a reading
        if (xQueueReceive(xDataQueue, &data, portMAX_DELAY) == pdTRUE) {
            Serial.println("STATUS:vSendTask,RUNNING");

            // ── Wi-Fi check / reconnect ───────────────────
            if (WiFi.status() != WL_CONNECTED) {
                Serial.println("WIFI:RECONNECTING");
                WiFi.reconnect();
                int retries = 0;
                while (WiFi.status() != WL_CONNECTED && retries < 20) {
                    vTaskDelay(pdMS_TO_TICKS(500));
                    retries++;
                }
            }

            if (WiFi.status() == WL_CONNECTED) {
                HTTPClient http;

                String url = String("http://api.thingspeak.com/update?api_key=")
                           + TS_WRITE_KEY
                           + "&field1=" + String(data.temp,  1)
                           + "&field2=" + String(data.humid, 1)
                           + "&field3=" + String(gAlertActive ? 1 : 0);

                http.begin(url);
                http.setTimeout(8000);
                int httpCode = http.GET();
                http.end();

                if (httpCode > 0) {
                    gPushCount++;
                    Serial.printf("TS_PUSH:OK,%d\r\n", gPushCount);
                } else {
                    Serial.printf("TS_PUSH:FAIL,%d\r\n", httpCode);
                }
            } else {
                Serial.println("TS_PUSH:NO_WIFI");
            }

            Serial.println("STATUS:vSendTask,BLOCKED");
        }
    }
}


// =============================================================
//  SETUP
// =============================================================
void setup() {
    Serial.begin(115200);
    delay(500);

    Serial.println("BOOT:STARTING");

    // ── DHT11 init ───────────────────────────────────────────
    dht.begin();
    Serial.println("BOOT:DHT11_INIT");

    // ── Wi-Fi ────────────────────────────────────────────────
    Serial.println("WIFI:CONNECTING");
    WiFi.mode(WIFI_STA);
    WiFi.begin(WIFI_SSID, WIFI_PASS);

    int retries = 0;
    while (WiFi.status() != WL_CONNECTED && retries < 30) {
        delay(500);
        retries++;
    }

    if (WiFi.status() == WL_CONNECTED) {
        Serial.printf("WIFI:CONNECTED,%s\r\n", WiFi.localIP().toString().c_str());
    } else {
        Serial.println("WIFI:FAILED");
    }

    // ── FreeRTOS primitives ──────────────────────────────────
    xDataMutex = xSemaphoreCreateMutex();
    xDataQueue = xQueueCreate(5, sizeof(SensorData_t));
    xCmdQueue  = xQueueCreate(5, sizeof(Command_t));

    if (!xDataMutex || !xDataQueue || !xCmdQueue) {
        Serial.println("BOOT:RTOS_INIT_FAILED");
        while (1);
    }

    // ── Create Tasks ─────────────────────────────────────────
    //                   function      name          stack   param  prio  handle
    xTaskCreate(vSensorTask, "SensorTask", 2048, NULL, 3, &xSensorTask);
    xTaskCreate(vAlertTask,  "AlertTask",  2048, NULL, 2, &xAlertTask);
    xTaskCreate(vCLITask,    "CLITask",    4096, NULL, 3, &xCLITask);
    xTaskCreate(vSendTask,   "SendTask",   8192, NULL, 1, &xSendTask);

    Serial.println("BOOT:OK");
}


// =============================================================
//  LOOP  –  unused; FreeRTOS scheduler owns execution
// =============================================================
void loop() {
    vTaskDelay(portMAX_DELAY);
}
