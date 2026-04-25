# Build & Distribute — WMS Print Agent (macOS)

## Construir el `.app`

```bash
cd ~/wms/print-agent
./build_mac.sh
```

Salida: `dist/WMS Print Agent.app`

Para distribuir, comprímelo como ZIP (preserva la firma ad-hoc de PyInstaller):

```bash
cd dist
zip -r -y "WMS Print Agent.zip" "WMS Print Agent.app"
```

## Instalación en la máquina del usuario

1. Descargar y descomprimir el ZIP.
2. Mover `WMS Print Agent.app` a `/Applications`.
3. **Primera apertura (obligatorio, sin firma):**
   - Doble click → macOS mostrará "no se puede abrir porque es de un desarrollador no identificado".
   - Click derecho sobre la app → **Abrir** → **Abrir** en el diálogo.
   - Solo la primera vez; después funciona con doble click normal.
4. Aparecerá un ícono 🖨️ en la barra de menú (arriba a la derecha).

## Inicio automático al login

Una vez abierta la app:
- **Ajustes del Sistema → General → Ítems de inicio de sesión → +** → seleccionar `WMS Print Agent.app`.

## Uso del menú

| Opción | Acción |
|---|---|
| **✓ Activo en localhost:9200** | Estado del servidor |
| **Abrir panel (/docs)** | Abre Swagger UI en el navegador |
| **Probar /health** | Verifica que el agente responde |
| **Ver logs** | Abre `~/Library/Logs/wms-print-agent.log` |
| **Salir** | Cierra el agente |

## Troubleshooting

- **No aparece el ícono:** revisar `~/Library/Logs/wms-print-agent.log`.
- **Puerto 9200 ocupado:** el agente no arrancará; cerrar la instancia previa.
- **Firewall:** macOS puede pedir permiso para aceptar conexiones entrantes en 9200.
- **Red local (mDNS/scan):** la primera vez pedirá permiso para "Red local" — aceptar.

## Actualizaciones

Para una nueva versión: editar `VERSION` en `agent.py` y en `agent.spec` (`CFBundleShortVersionString`), rebuild con `./build_mac.sh`, redistribuir el ZIP.
