# Guía de lanzamiento: Canal VIP de Telegram

Paso a paso para salir a cobrar con `monitor-precios` sin infraestructura extra desde el día 1.

## 1. Crear el bot y los dos canales

1. En Telegram, abrí `@BotFather` y enviá `/newbot`.
   - Guardá el **Token** (`123456:ABC-...`) y el **usuario del bot** (sin `@`).
2. Creá dos canales en Telegram:
   - **Canal Público Gratis** (con username público, ej. `@cazadorpreciosar`).
   - **Canal Privado VIP** (sin username público; solo se entra por enlace de un solo uso).
3. En **ambos** canales, entrá a Administradores y agregá tu bot con estos permisos:
   - Publicar mensajes (`can_post_messages`).
   - Invitar usuarios mediante enlace (`can_invite_users`) — obligatorio en el VIP.
   - Expulsar usuarios (`can_restrict_members`) — obligatorio en el VIP para las bajas automáticas al vencer.
4. Obtené el ID numérico `-100...` de cada canal:
   - Reenviá un mensaje de cada canal a `@userinfobot` o `@RawDataBot` y copiá el campo `forward_from_chat.id` (ej. `-1002345678901`).

## 2. Configurar el panel local

1. En **Tiendas y Config**:
   - Pegá tu `Telegram Bot Token` y tu `Telegram Chat ID` personal (administrador).
   - Activá `Enviar alertas por Telegram` y `Permitir controlar el monitor desde Telegram`.
   - Guardá la configuración.
2. En **Telegram VIP**:
   - Cargá el nombre comercial (ej. `Cazador de Precios AR`), región `AR` y moneda `ARS`.
   - Activá **Canal Privado VIP**, pegá su ID `-100...` y dejá puntaje mínimo en `75`.
   - Activá **Canal Público Gratis**, pegá su `@usuario` o ID `-100...`, delay en `20` minutos, puntaje mínimo `78` y tope `6` alertas por hora.
   - Activá **Habilitar bot público** y completá el usuario del bot (sin `@`).
   - Tocá **Guardar configuración Telegram**.
3. Validá los permisos reales:
   - Tocá **Verificar bot y canales** (debe confirmar `publica, invita, expulsa` en el VIP).
   - Tocá **Probar canal VIP** y **Probar canal Gratis** para ver el formato final con botones.

Nota de privacidad: las alertas de tus reglas personales (`watchlist_hit`) y las alertas de prueba nunca se publican automáticamente en los canales VIP o Gratis.

## 3. Cobros desde el día 1

### Opción A: Mercado Pago (ARS) — modo simple sin API
- Creá un link de pago fijo en Mercado Pago (`https://mpago.la/...`) por el precio del plan (sugerido para arrancar: `$9.900` a `$14.900` ARS/mes, con precio fundador para los primeros 20 miembros).
- Pegalo en **Link de pago Mercado Pago**.
- Flujo del cliente: abre `/start` en tu bot, toca `Pagar en ARS (Mercado Pago)`, paga y toca `Ya pagué, avisar para activar`. Te llega un mensaje en tu Telegram privado con botones `Aprobar VIP 30d` y `Rechazar`. Al aprobar, el bot crea un enlace único y se lo manda al comprador por DM.

### Opción B: Mercado Pago (ARS) — modo 100% automático
- Entrá a Mercado Pago Developers, creá una app y copiá el **Access Token de producción** (`APP_USR-...`).
- Pegalo en **Mercado Pago Access Token**.
- El bot genera un checkout por usuario con referencia `mpvip:<telegram_user_id>:<timestamp>` y verifica pagos aprobados cada 60 segundos. No interfiere con otros cobros de la misma cuenta de Mercado Pago porque solo procesa el prefijo `mpvip:`. No hace falta dominio público ni webhook.

### Opción C: Telegram Stars (XTR) — cobro nativo global
- Configurá `Precio en Telegram Stars` (ej. `450` Stars).
- Funciona sin pasarela externa ni servidor público: Telegram cobra dentro del chat, confirma `pre_checkout_query` y el bot acredita el acceso al instante.

### Opción D: Whop (USD) — exterior / cobro recurrente
- Si querés cobrar en USD recurrente, creá el producto en Whop y pegá el link en **Checkout Whop USD**.
- Para altas/bajas manuales desde Telegram usás `/vip_alta <user_id> 30` y `/vip_baja <user_id>` (o la tabla de suscriptores del panel).

## 4. Arranque comercial rápido

1. Publicá primero el **Canal Público Gratis** durante 5 a 7 días para juntar historial real de capturas (errores de precio, descuentos fuertes y cuotas sin interés reales con fecha y hora).
2. Compartí capturas concretas de alertas reales en comunidades de ofertas, grupos de hardware PC, Discord de revendedores, Reddit (respetando siempre las reglas del subreddit, sin spam comercial) y X/Instagram.
3. En cada alerta del canal gratis el bot ya agrega el aviso de demora (`Publicado en VIP hace 20 min`) y el botón `Entrar al VIP en tiempo real`.
4. Comandos útiles de administración en tu chat privado con el bot:
   - `/vip_stats`
   - `/vip_lista`
   - `/vip_alta <user_id> [dias] [nota]`
   - `/vip_baja <user_id>`
   - `/difundir <alert_id>`

## 5. Clonar a México, Chile o Brasil (Fase 2)

El motor de difusión y cobros ya está desacoplado por región (`broadcast_region`), moneda (`broadcast_currency`) y marca (`broadcast_brand_name`). Para abrir otro país:

1. Creá un segundo bot y dos canales nuevos para el país destino.
2. Levantá otra instancia con `MONITOR_DATA_DIR` apuntando a una carpeta separada (ej. `data_mx`), `broadcast_region: "MX"`, `broadcast_currency: "MXN"`.
3. Cargá en `stores_catalog.py` tiendas VTEX, Tiendanube, WooCommerce y Magento del país (reutilizan exactamente los mismos adaptadores ya escritos).
