# Lanzamiento México (Cazador de Precios MX)

La instancia MX usa el mismo código que la de Argentina, pero corre aparte: tiene su propia base (`data-mx/`), su propio bot de Telegram y sus propios canales. Se elige con `MONITOR_COUNTRY=MX`.

## 1. Qué incluye

- 35 tiendas verificadas con API pública o datos públicos indexados:
  - Retail y electrónica: Elektra, Chedraui, OfficeMax, Mixup, iShop Mixup, Sony Store, Sears, Whirlpool, Oster, Steren y MOBO.
  - Línea blanca y hogar: Maytag, Acros, T-fal, Kärcher, Colchas Concord, Dormimundo y Miniso.
  - Hardware PC: MiPC, PCMIG y PC Digital.
  - Música: Audio Music.
  - Deportes, moda, belleza, salud, libros y juguetes: Deportes Martí, ASICS, The North Face, Charly, Timberland, Vans, Levi's, Studio F, Julio, Sally Beauty, GNC, Librerías Gandhi y Juguetrón.
- Stock real por CP con simulación VTEX (`MEX`, CP por defecto `06600`, CDMX).
- Meses sin intereses (MSI) detectados en VTEX: Elektra e iShop hasta 24, Chedraui 18.
- Precios en MXN con formato local `$12,499`. Los umbrales de detección se reescalan solos desde los de AR (`app/country.py`).
- Tipo de cambio USD/MXN desde open.er-api.com.
- Mercado Libre MX (`MLM`) queda listo pero apagado: necesita OAuth con una app registrada en developers.mercadolibre.com.mx.

## Tiendas excluidas o desactivadas temporalmente

- Bodega Aurrera: la página entrega datos SSR, pero las respuestas varían con anti-bot y no quedó estable.
- DDTech, Cyberpuerta y Liverpool: requieren Cloudflare, SPA o APIs privadas más complejas.
- Coppel, Walmart, Sanborns y PCEL: los endpoints públicos probados bloquearon o no devolvieron datos consistentes.
- Mercado Libre MX: espera OAuth antes de activarse.

## 2. Crear el bot y los canales

1. En `@BotFather`, crear un bot **nuevo** (no reutilizar el de AR), por ejemplo `@cazador_mx_bot`.
2. Crear el canal público gratis (por ejemplo `@cazadorpreciosmx`) y el canal privado VIP.
3. Agregar el bot como administrador en los dos canales, con permiso para publicar, invitar por enlace y expulsar. Ser admin también le permite registrar quién entra.
4. Sacar el ID `-100...` de cada canal igual que en la guía de AR (`TELEGRAM_LAUNCH_PLAYBOOK.md`).

## 3. Levantar la instancia

En la PC (Windows):

```
iniciar_monitor_mx.bat
```

El panel queda en http://127.0.0.1:8766. Argentina sigue en el 8765 y las dos instancias pueden correr a la vez.

En el VPS (Docker):

```bash
docker compose --profile mx up -d --build
ssh -L 8766:127.0.0.1:8766 root@IP_VPS
```

En el panel MX, cargar el token del bot MX, el chat ID del dueño, los IDs de los canales y el usuario del bot, y activar el bot público. El nombre comercial, la moneda y la región ya vienen como `Cazador de Precios MX`, `MXN` y `MX`.

## 4. Cobros

> Las cuentas de Mercado Pago son por país. Una cuenta argentina no cobra en MXN.

- **Telegram Stars:** funciona igual en todos los países. Es el medio principal para MX desde el día 1.
- **Whop (USD):** checkout global con tarjeta. Pegar el link en `whop_checkout_url`.
- **Mercado Pago MX:** solo si hay una cuenta mexicana. En ese caso, cargar su token en `mp_access_token` del panel MX.

El precio por defecto es $99 MXN por 30 días. Para referencia, el plan AR de $9.900 ARS equivale a unos USD 6, que son unos $110 MXN.

## 5. Antes de difundir

- Dejar correr 24 a 48 h para juntar historial. Las alertas de caída histórica necesitan precios previos.
- Usar **Probar canal VIP** y **Probar canal Gratis** desde el panel MX para ver el formato real con MSI.
- Revisar en el panel las primeras alertas de `spec_outlier` y descartar falsos positivos antes de abrir el canal.
