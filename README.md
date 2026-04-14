# WMS Print Agent

Agente local que corre **fuera de Docker** en la máquina del usuario.
Expone `http://localhost:9200` con tres funciones:

| Endpoint | Descripción |
|---|---|
| `GET /health` | Estado del agente |
| `GET /printers` | Lista de impresoras del último escaneo |
| `POST /discover` | Escanea la red local buscando impresoras en puerto 9100 |
| `POST /print` | Envía ZPL a una impresora via TCP |

---

## Instalación

```bash
cd ~/wms/print-agent

# Crear virtualenv (recomendado)
python3 -m venv venv
source venv/bin/activate

# Instalar dependencias
pip install -r requirements.txt
```

## Uso

```bash
# Activar entorno (si usas venv)
source ~/wms/print-agent/venv/bin/activate

# Iniciar el agente
python ~/wms/print-agent/agent.py
```

El agente queda corriendo en `http://localhost:9200`.

---

## Endpoints

### GET /health
```bash
curl http://localhost:9200/health
# → {"status":"ok","version":"1.0.0","printers_in_registry":0}
```

### POST /discover
Escanea la red local buscando impresoras ZPL en el puerto TCP 9100.
Identifica impresoras Zebra via el comando `~HI`.

```bash
# Auto-detectar subred
curl -X POST http://localhost:9200/discover \
  -H "Content-Type: application/json" \
  -d '{"timeout": 1.5}'

# Especificar subred manualmente
curl -X POST http://localhost:9200/discover \
  -H "Content-Type: application/json" \
  -d '{"subnet": "192.168.1.0/24", "timeout": 1.5}'
```

**Respuesta:**
```json
{
  "printers": [
    {
      "host": "192.168.1.30",
      "port": 9100,
      "name": "Zebra ZD230-200dpi",
      "model": "ZD230-200dpi",
      "manufacturer": "Zebra",
      "firmware": "V89.21.37Z",
      "already_registered": false
    }
  ],
  "scan_time_ms": 1842,
  "subnet_scanned": "192.168.1.0/24"
}
```

### POST /print — JSON
```bash
curl -X POST http://localhost:9200/print \
  -H "Content-Type: application/json" \
  -d '{"host": "192.168.1.30", "port": 9100, "zpl": "^XA^FO50,50^ADN,36,20^FDHola^FS^XZ"}'
```

### POST /print — texto plano (compatibilidad con SlotPrintDrawer)
```bash
curl -X POST "http://localhost:9200/print?host=192.168.1.30&port=9100" \
  -H "Content-Type: text/plain" \
  --data-binary "^XA^FO50,50^ADN,36,20^FDHola^FS^XZ"
```

---

## Iniciar automáticamente (macOS)

Crea un Launch Agent para que inicie con el sistema:

```bash
cat > ~/Library/LaunchAgents/com.wms.print-agent.plist << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.wms.print-agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOUR_USER/wms/print-agent/venv/bin/python</string>
    <string>/Users/YOUR_USER/wms/print-agent/agent.py</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/tmp/wms-print-agent.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/wms-print-agent.err</string>
</dict>
</plist>
EOF

# Reemplaza YOUR_USER con tu usuario
# Carga el agente:
launchctl load ~/Library/LaunchAgents/com.wms.print-agent.plist
```
