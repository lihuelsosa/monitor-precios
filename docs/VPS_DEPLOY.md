# Despliegue 24/7 en VPS (Docker)

Con un VPS económico (1 vCPU, 1–2 GB RAM, ~USD 4–5/mes en Hetzner, Contabo o DigitalOcean) el monitor corre las 24 h sin depender de tu PC, capturando las cargas de precios de madrugada (`00:00–02:00 ART`).

## 1. Preparar el servidor (Ubuntu 22.04 / 24.04)

```bash
apt update && apt install -y docker.io docker-compose-plugin git
git clone https://github.com/lihuelsosa/monitor-precios.git /opt/monitor-precios
cd /opt/monitor-precios
```

## 2. Migrar tu base actual (conserva tiendas, bot, MP, Whop y suscriptores)

Desde tu PC (con `monitor-precios` detenido o después de copiar el checkpoint):

```bash
scp C:\Users\asusr\.gemini\antigravity\scratch\monitor-precios\data\monitor.db root@IP_VPS:/opt/monitor-precios/data/monitor.db
```

*(Asegurate de que `/opt/monitor-precios/data` exista antes en el VPS: `mkdir -p /opt/monitor-precios/data`.)*

## 3. Levantar 24/7

```bash
cd /opt/monitor-precios
docker compose up -d --build
docker compose logs -f --tail 50
```

## 4. Acceder al panel web de forma segura

`docker-compose.yml` publica el puerto únicamente en `127.0.0.1:8765`, así el panel de administración nunca queda expuesto a internet público. Para abrirlo desde tu PC:

```bash
ssh -L 8765:127.0.0.1:8765 root@IP_VPS
```

Y abrí `http://127.0.0.1:8765` en tu navegador.
*(El bot de Telegram, los canales VIP/Gratis, Mercado Pago y el aviso de 100 suscriptores funcionan solos sin mantener el túnel SSH abierto.)*

## 5. Actualizar en el futuro

```bash
cd /opt/monitor-precios
git pull
docker compose up -d --build
```
