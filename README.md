# Real-Time-IoT-CLI
Created a Real time command line interface which performs real time task allocation and scheduling for ESP32 based IoT application of Temperature and Humidity monitor , uploading the values to cloud(Thingspeak)
## Features
### CLI Commands
1. pause-> Suspend sensor task on ESP32 <br>
2. resume-> Resume sensor task <br>
3. status-> Force ESP32 to print current state <br>
4. interval 30-> Set interval to 30 s (min 15 s)<br>
5. alert temp 38-> Alert when temp > 38 °C <br>
6. alert humid 75-> Alert when humidity > 75 % <br>
7. log start-> Save serial data to timestamped CSV <br>
8. log stop-> Stop logging <br>
9. clear-> Clear terminal <br>
10. help-> Show command list <br>
11. quit-> Exit dashboard <br>
