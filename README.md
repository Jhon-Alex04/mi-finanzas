# Cuentas claras

Finanzas personales y de negocio en pesos colombianos: ingresos y gastos, deudas, fondo de emergencia, ahorro y ventas del negocio. Funciona en el navegador y guarda todo en una base de datos SQLite.

## Cómo correrla

Necesitas Python 3.9 o superior. No hay nada que instalar.

1. Pon `app.py` e `index.html` en la misma carpeta.
2. En esa carpeta ejecuta `python3 app.py`.
3. Abre http://127.0.0.1:8000 en el navegador.

La base de datos es el archivo `cuentas.db`, que se crea solo la primera vez. Para hacer una copia de seguridad, copia ese archivo con el servidor detenido. También puedes descargar un CSV o un JSON desde la pestaña Resumen.

## Opciones

Se configuran con variables de entorno:

| Variable | Para qué sirve | Por defecto |
| --- | --- | --- |
| `PORT` | Puerto del servidor | `8000` |
| `HOST` | Dirección. Usa `0.0.0.0` para servirla en una red o en un hosting | `127.0.0.1` |
| `DB_PATH` | Dónde queda el archivo de la base de datos | `cuentas.db` junto a `app.py` |
| `APP_PASSWORD` | Si la defines, el navegador pide esa contraseña (el usuario puede ser cualquiera). Es obligatoria cuando `HOST` no es local: sin ella el servidor se niega a arrancar | sin contraseña |

Ejemplo: `APP_PASSWORD=mi-clave PORT=3000 python3 app.py`

## Ponerla en internet

Pasos para Railway (en otros hostings es casi igual):

1. Crea un repositorio privado en GitHub y sube `app.py`, `index.html` y `.gitignore`. No subas `cuentas.db`.
2. En Railway crea un proyecto nuevo y elige desplegar desde ese repositorio. Railway reconoce `app.py` y lo ejecuta solo; si te pide un comando de inicio, escribe `python3 app.py` en los ajustes del servicio.
3. En las variables del servicio agrega `HOST` = `0.0.0.0`, `APP_PASSWORD` = una contraseña larga y `DB_PATH` = `/data/cuentas.db`.
4. Crea un volumen, conéctalo al servicio y monta su ruta en `/data`. Sin volumen, la base de datos se borra en cada despliegue y el servidor avisa que la carpeta no existe.
5. En los ajustes del servicio, sección Networking, pulsa Generate Domain. Esa dirección https es tu app.
6. Registra un movimiento, reinicia el servicio y comprueba que sigue ahí.

Si en los registros aparece un error de permisos al abrir la base de datos, agrega la variable `RAILWAY_RUN_UID` = `0`.

Usa siempre la dirección con https: la contraseña viaja en cada solicitud y sin https puede verse en el camino.

Esta versión es para una sola persona o un hogar: todos los que entren con la contraseña ven los mismos datos.

## Tablas de la base de datos

- `tx`: movimientos (`scope` personal o negocio, `type` in o out, categoría, descripción, monto, fecha)
- `debts`: deudas (saldo, tasa efectiva anual, cuota mensual, día de pago)
- `goals`: fondo de emergencia y metas de ahorro (meta, ahorrado, historial)
- `cfg`: ajustes (meses de meta del fondo de emergencia, estrategia de pago de deudas)

Puedes abrir `cuentas.db` con cualquier visor de SQLite, por ejemplo DB Browser for SQLite.
