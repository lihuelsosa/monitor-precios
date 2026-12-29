# Monitor de Precios — Cazador Pro v3

Monitor continuo local para detectar caídas fuertes de precio, posibles errores de carga ("precios bug"), anomalías cruzadas entre tiendas, oportunidades con cuotas sin interés y stock real para tu Código Postal en tiendas de electrónica, hardware PC, sintetizadores, máquinas de ritmo, equipamiento de música electrónica y pedales de guitarra de Argentina.

## Tiendas incluidas (46 activas + Mercado Libre OAuth)
- **Retail de electrónica y tecnología (VTEX, Magento GraphQL y Megatone):** Frávega, Megatone, Rodó, Oscar Barbieri, Fava, Bringeri, Provincia Compras, Naldo, On City, Carrefour Electro, Cetrogar, Castillo, Casa Silvia, Jumbo Electro, Disco Electro, Vea Electro, Easy Electro, Más Online (ChangoMâs), Pardo y Coppel.
- **Tiendas oficiales de marcas (VTEX):** Samsung Store AR, Sony Store AR, Motorola Store AR, Tienda Exo AR, Tienda Philips AR, Whirlpool Store AR, Electrolux Store AR, Oster Store AR y Liliana Store AR.
- **Hardware PC y Gaming:** Compra Gamer (catálogo completo JSON) y **HardGamers** (+30 casas de hardware PC argentinas en 14 categorías).
- **Sintetizadores, Máquinas de Ritmo, Música Electrónica y Pedales de Guitarra (15 casas de música AR):**
  - *Tiendanube:* PC MIDI Center, Baires Rocks, Compás Uno, Kairon Music, Larpon, Famusic, Free Music, Music Solutions y DaCapo Música.
  - *WooCommerce Store API:* Show Music, Eco Music y Blues Instrumentos.
  - *Catálogo HCM Música:* Underground Música, Get Back Música y La Fusa Instrumentos.
- **Mercado Libre AR (opcional, API oficial OAuth):** listo para activar desde **Tiendas y Config** con tu token gratuito de [developers.mercadolibre.com.ar](https://developers.mercadolibre.com.ar/) (incluye Sintetizadores, Controladores MIDI, Pedales/Pedaleras, Interfaces de Audio y Controladores DJ).

## Funciones principales
- **Verificación real por Código Postal:** antes de alertar en Frávega y tiendas VTEX, simula el envío (`orderForms/simulation`) para tu CP y descarta stock fantasma que no llega a tu ubicación.
- **Cuotas Sin Interés (CSI) + Link Directo al Carrito:** extrae cuotas sin interés verificadas (hasta 18 y 24 CSI) y genera enlace directo al carrito en tiendas VTEX (sin auto-compra, siempre revisás y confirmás vos).
- **Escáner en doble carril:** carril rápido cada 90 s para tus URLs seguidas y ofertas calientes + escaneo profundo completo de las 20 tiendas cada 5 min.
- **Pestaña Oportunidades:** cruza precios entre tiendas para mostrar los mejores precios debajo del consenso de mercado y los mínimos históricos reales.
- **Bot de Telegram interactivo (opcional):** controlá tu PC desde el celular con `/estado`, `/buscar <modelo>`, `/ofertas`, `/seguir <palabra/url> [precio]`, `/reglas`, `/escanear`, `/pausar` y `/reanudar`.
- **Dólar MEP / Blue / Oficial en vivo** (`dolarapi.com`), comparador multi-tienda + acceso rápido a Mercado Libre, Radar de Cambios, Exportar CSV y respaldo JSON de tus reglas.

## Accesos rápidos en Windows
- `Monitor de Precios.exe` (también copiado al Escritorio): ejecutable autónomo sin consola que con un click inicia el monitor y abre el panel; al volver a abrirlo lo baja. Incluye ícono en la bandeja del sistema para abrir el panel, reiniciar, ver `data\server.log` o detenerlo.
- `iniciar_monitor.bat`: inicia el servidor y abre [http://127.0.0.1:8765](http://127.0.0.1:8765).
- `abrir_panel.bat`: abre el panel web si ya está corriendo en segundo plano.
- `detener_monitor.bat`: detiene el servidor local en el puerto 8765.
- `instalar_inicio_windows.ps1`: lo deja arrancando solo en segundo plano al iniciar Windows (`-Desinstalar` para quitarlo).
