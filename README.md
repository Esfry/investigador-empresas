# Investigador de empresas

Web para el equipo de BI: investiga empresas en internet con Gemini, busca sus contactos en Apollo y
devuelve filas listas para el Excel maestro, **cada dato con su fuente y la cita que lo respalda**. Gratis, con un perfil por persona
(sin contraseña) y un modo administrador con contraseña.

## Las tres investigaciones

Se hace **una por consulta**: buscan cosas distintas, piden datos distintos y llenan hojas distintas.

| Investigación | Hoja (columnas) | Sobre quién | Qué busca |
|---|---|---|---|
| Perfilamiento | Perfilamiento Empresa (18) | la empresa del plan comercial | razón social oficial, identificación, año de matrícula, estado, casa matriz directa (N+1) con su identificación y año de inicio, y la global |
| Grupo empresarial | Grupo Empresarial (23) | la casa matriz directa de la empresa | sus filiales, con la empresa del plan comercial, la matriz global y la directa en cada fila |
| Infraestructura | Infraestructura (14) | **la casa matriz directa** | plantas, centrales, subestaciones, sedes, almacenes, puertos; y la IA sugiere activos críticos y pruebas NDT |

Las columnas son exactamente las de las hojas del Excel maestro, en el mismo orden (están en
`core/schemas.py`). Detalles:

- **Perfilamiento:** «Tipo Campo SF» e «ID Empresa SF» (Salesforce) quedan vacías. En las columnas
  CASA MATRIZ va la **directa**; la global se anota en Observaciones. «PERFILAMIENTO» dice *Completo* si se
  encontró y verificó todo, o *Incompleto*. Las fuentes van en «Fuentes».
- **Grupo empresarial:** «VERIFICADO» dice *SI* o *POR REVISAR*. Esta hoja no tiene columna de fuentes: van en
  la hoja «Revisión» del Excel y en el panel de evidencia de la app. Si no escribes la casa matriz, se toma de
  un Perfilamiento ya hecho; la global se toma del Perfilamiento o de las fuentes del grupo.
- **Infraestructura:** se investiga la casa matriz directa, no la empresa del plan comercial. Si pegas filas
  del Perfilamiento, se toman las columnas de la casa matriz y cada matriz se investiga una sola vez.
  «Tipo Activos Críticos» y «Pruebas NDT aplicables» **no salen de las fuentes**: los sugiere la IA con criterio
  técnico según el tipo de instalación. En la app y en el Excel quedan marcados como sugerencia, y al copiar
  puedes decidir si llevan la marca «(sugerido por IA)».

## Contactos (Apollo)

La pestaña **Contactos** arma la hoja «Contactos» (18 columnas) desde Apollo, empresa por empresa:

1. **Empresas:** eliges el país (Ecuador por defecto) y pegas las filas del perfilamiento tal como están en
   el Excel. Entran todas, tengan o no LinkedIn. Con el sitio web, Apollo encuentra la empresa exacta; sin
   él, la busca por nombre **solo entre las empresas de ese país**, para no confundirla con una parecida de
   otro país («Cualquier país» quita el filtro). Si en «Nombre en Apollo» pegas el enlace de la empresa en
   Apollo (`app.apollo.io/#/organizations/…`), va directo a ella. Con **«Contactos de»** eliges de qué país deben ser las personas (Ecuador por defecto, o cualquier país).
2. **Buscar (gratis):** trae las personas de la empresa con correo verificado, en cualquier país. Apollo
   solo muestra nombre y cargo hasta revelar, y el cargo es lo que se revisa.
3. **Revisar:** la app deja marcados hasta 15, primero los cargos altos comerciales, luego gerencia y
   jefes técnicos (ingeniería, proyectos, calidad, mantenimiento, operaciones, logística), y al final
   supervisores e ingenieros. RRHH, aseo, vigilancia y cargos de apoyo (analistas, asistentes, técnicos,
   ejecutivos de ventas) no se marcan. Finanzas, legal, sistemas y comunicación quedan al final.
4. **Confirmar:** revela los correos de los marcados (**1 crédito de Apollo por persona**). Antes avisa
   cuánto cuesta. Lo ya revelado no se vuelve a pagar, ni en otra empresa. Ahí se clasifican AREA y ROLE
   (se pueden corregir) y la empresa entra al **archivo final** (copiar, Excel o CSV). La columna de
   Salesforce sale en blanco.

Cuando terminan un grupo de empresas, **«Terminar grupo y limpiar»** lo pasa al **historial de contactos**
(pestaña Historial dentro de Contactos, aparte del de investigaciones) y deja Contactos vacío para el
siguiente. Desde el historial se reabre cada grupo, se baja su Excel o se devuelve a Contactos. Si una
empresa ya trabajada vuelve en otro grupo, se trae de ahí con su selección, sin consultar Apollo ni volver
a cobrar lo revelado.

Los créditos gastados se ven en Contactos y en Consumo (hoy, este mes y por persona). En Ajustes, el
administrador pone el **tope diario de créditos** del equipo, el precio por crédito (para ver el costo) y
si solo él puede confirmar. La clave va en `APOLLO_API_KEY` y debe ser una *master key*.

## Cómo funciona

```
búsqueda web gratis ─► lee las páginas
                    ─► Gemini extrae lo pedido, con fuente y cita textual
                    ─► verificación: (1) la cita debe estar en la fuente  (2) un segundo modelo audita
                    ─► filas con las columnas EXACTAS de la hoja ─► copiar a Excel / descargar .xlsx
```

- Lo que no tiene respaldo se **descarta**; lo dudoso queda **por revisar** (en amarillo en el Excel).
- Haz clic en una fila para ver su **evidencia**: la cita textual y el enlace a la página.
- Lo verificado se guarda: repetir una consulta no gasta cuota. El Grupo empresarial se comparte entre
  empresas de la misma matriz, y si la empresa ya fue perfilada, su casa matriz se toma de ahí.
  Un resultado vacío no se guarda, para que la próxima vez se vuelva a intentar.
- Si el modelo elegido está saturado (error 503), la app pasa sola a un modelo de respaldo.
- Las investigaciones corren en una cola, de una en una, para respetar el límite por minuto de Gemini.
  Puedes cerrar la página: siguen corriendo y quedan en el Historial.

## Usarla en tu computador

```powershell
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

Se abre en <http://localhost:8000>. Con `python run.py --red` también la ven otros equipos de tu red
(te muestra la dirección).

**Entrar:** cada persona toca su nombre, sin contraseña. El nombre solo sirve para saber quién lanzó cada
investigación y cuánto gastó; el historial y el consumo los ven todos.

**Modo administrador:** solo el perfil `ADMIN` (Esteban) puede entrar en él, desde la página inicial o en
*Ajustes*, y pide contraseña: la de `CLAVE_ADMIN` en `.env` (si no está, la que ese perfil tenía guardada
de la versión anterior). En ese modo se cambian el modelo de Gemini (uno para todo el equipo), la cuota
diaria y las **columnas de las hojas**: quitar una que ya no usen, cambiarle el encabezado, moverla o
agregar columnas vacías para que el pegado siga cuadrando. Eso afecta la tabla, el copiado y el Excel.

**Varias personas a la vez:** sí. Las investigaciones se turnan empresa por empresa, así que todas avanzan
al mismo tiempo y una consulta corta no espera a que termine un lote grande. Van por turnos (y no en
paralelo) porque la cuota de Gemini es de la clave, compartida por todo el equipo.

**Atajos de trabajo:**
- *Seguir con:* al terminar un Perfilamiento, un clic arranca el Grupo empresarial o la Infraestructura de sus
  casas matrices con lo que ya encontró (solo datos verificados). Desde Grupo se sigue con Infraestructura.
- *Continuar donde quedó:* si una investigación se corta (límite de Gemini, reinicio, cancelada), sigue desde
  la empresa donde iba sin repetir lo hecho. *Buscar de nuevo* la repite sin usar lo guardado.
- *Fichas o tabla:* el Perfilamiento se ve como ficha por empresa (y todo, en el celular); se cambia arriba
  de los resultados.
- *Historial:* filtro por investigación, búsqueda por empresa o persona, y marcar varias para bajar **un solo
  Excel** con las hojas Perfilamiento, Grupo e Infraestructura llenas.

**Fuentes:** lee páginas web y también **PDF** (memorias anuales, informes), y de cada una se queda con los
trozos que hablan de la empresa y del tema, no solo con el principio de la página.

Configuración en `.env` (copia `.env.example`): la clave de Gemini, los perfiles y lo demás está explicado
ahí.

## Elegir el modelo

```powershell
python diagnostico.py
```

Prueba los modelos de tu clave con una extracción de respuesta conocida (con un minuto máximo por modelo) y
te dice cuál rinde mejor; también comprueba que la búsqueda web funcione desde tu red. Gasta muy poca cuota.

El 27-oct-2026, con la clave del equipo: `gemini-flash-lite-latest` acertó todo en 3 segundos;
`gemini-flash-latest` y `gemini-3.8-flash` también acertaron, pero tardaron 3 y 9 minutos; los Pro y los Omni
no tienen cuota gratuita. Por eso el modelo por defecto es `gemini-flash-lite-latest`, con
`gemini-3.5-flash-lite` y `gemini-flash-latest` de respaldo si está saturado. Cada persona puede cambiar el
suyo en *Ajustes*. Ninguna llamada espera más de 60 segundos (`GEMINI_TIMEOUT`): si se pasa, se usa el respaldo. Y toda la llamada, con reintentos y respaldos, se corta a los 120 s (`GEMINI_TOTAL_S`).

## Publicar en internet (gratis)

Se usan dos servicios gratuitos que **no piden tarjeta**:
**Render** para la web y **Neon** para la base de datos. Render borra sus archivos cada vez que se
duerme, por eso la base no puede quedar en un archivo y va en Neon, que no expira.

1. **GitHub.** Crea un repositorio **privado** y sube esta carpeta. El `.gitignore` ya excluye `.env`,
   `data/` y `.venv`, así que tu clave no se sube.
2. **Neon** (<https://neon.com>). Crea una cuenta y un proyecto, y copia la *connection string*
   (empieza por `postgresql://`).
3. **Buscadores de respaldo** (gratis, sin tarjeta). DuckDuckGo suele bloquear a los servidores en la nube,
   así que conviene tener al menos uno; se usan en este orden y solo si el anterior no trae nada:
   - **Tavily** (<https://app.tavily.com>): 1.000 búsquedas al mes → `TAVILY_API_KEY`.
   - **Exa** (<https://dashboard.exa.ai>): capa gratis mensual, índice propio, bueno para empresas → `EXA_API_KEY`.
   - **Firecrawl** (<https://www.firecrawl.dev>): 1.000 créditos al mes → `FIRECRAWL_API_KEY`. Sobre todo
     **lee las páginas que salen vacías** (sitios hechos con JavaScript, bloqueos, PDF difíciles) cuando Jina
     tampoco puede. Gasta 1 crédito por página y 2 por búsqueda; el tope del equipo es `FIRECRAWL_TOPE_MES`
     (900 por defecto) y el consumo del mes se ve arriba, junto al de Apollo.
   - **Jina Reader** no necesita clave: lee gratis las páginas vacías antes de gastar Firecrawl
     (20 por minuto; con `JINA_API_KEY`, más). Se apaga con `JINA=0`.
4. **Render** (<https://render.com>). Entra con tu cuenta de GitHub, elige *New → Blueprint* y selecciona
   el repositorio. Render lee `render.yaml` y te pide cinco valores: `GEMINI_API_KEY`, `DATABASE_URL`
   (la de Neon), `CLAVE_ADMIN` (la contraseña del modo administrador; no la compartas), `TAVILY_API_KEY`,
   `EXA_API_KEY`, `FIRECRAWL_API_KEY` (las que tengas; las vacías se ignoran) y `APOLLO_API_KEY` (para Contactos).
5. Al terminar, Render te da una dirección `https://….onrender.com`. Esa es la página.

Para pasar tu historial local a la base en línea no hace falta nada: lo guardado se rehace solo cuando se
vuelve a consultar.

**Lo que hay que saber del plan gratis de Render:** se duerme tras 15 minutos sin visitas y tarda cerca de
un minuto en despertar. Si lanzas un lote grande y cierras la página, podría dormirse a mitad: al
despertar sigue donde iba, sin repetir ni pagar dos veces lo terminado. Para lotes grandes, deja la página
abierta y termina antes.

**La página queda abierta:** cualquiera que tenga la dirección puede entrar tocando un nombre y gastar la
cuota de Gemini del equipo y, al confirmar contactos, créditos de Apollo (por eso existe el tope diario).
No se indexa en buscadores, así que no la encuentra nadie que no tenga el link:
compártelo solo con el equipo.

## Cuota de Gemini

*Consumo* muestra lo gastado hoy por el equipo y por persona, desde la medianoche en hora del Pacífico, que es
cuando Google reinicia la cuota. Google ya no publica la cuota gratuita por modelo: mírala en
<https://aistudio.google.com/rate-limit> y escríbela en *Ajustes* para ver cuánto queda.

## Seguridad

- Los perfiles no tienen contraseña (decisión del equipo): quien tenga el link puede usar la herramienta.
  Lo que cambia la configuración (modelo, cuota, columnas) pide la contraseña de administrador. Cinco
  intentos fallidos la bloquean 15 minutos. `CLAVE_ADMIN` solo se guarda en memoria como hash.
- Solo existen los perfiles de `USUARIOS`; nadie puede crear perfiles desde la web.
- La página no se indexa en buscadores. La API rechaza peticiones que no vengan de la propia página.
- El texto que viene de la web se neutraliza para que no se ejecute como fórmula al pegarlo en Excel.
- La app solo envía a Google y al buscador nombres de empresa, identificaciones y texto de páginas
  públicas. **No metas contactos de Apollo ni datos de Salesforce.** En las capas gratuitas el proveedor
  puede usar lo que envías para mejorar sus modelos.

## Limitaciones

- La búsqueda integrada de Gemini no está en la capa gratuita: buscan DuckDuckGo, Tavily, Exa o Firecrawl
  (en ese orden) y Gemini solo lee lo encontrado.
- **Las columnas de Perfilamiento son una reconstrucción.** Si tu hoja real es distinta, se corrigen en un
  solo lugar: `PERFIL_COLS` en `core/schemas.py`.
- Con modelos gratuitos habrá más `No encontrado` y más filas por revisar que con modelos de pago.
  **Revisa siempre antes de pegar**, sobre todo identificaciones y la pertenencia al grupo.
- No llena formularios de los registros oficiales (SUNAT, RUES, SII, el portal de accionistas de la SCVS…): llega a
  sus páginas solo si están indexadas. Las guías de `guias/` apuntan las búsquedas a esas fuentes con `site:`.

## Casa matriz directa y sitios oficiales

La casa matriz directa deriva el grupo empresarial y la infraestructura, así que es lo que más se cuida:

- **Segunda pasada.** Si el perfilamiento no deja confirmada la casa matriz directa (o su identificación), se hace otra
  búsqueda con fuentes distintas: los registros oficiales de cada país (consultas `matriz:` de `guias/paises/`) y la web de
  la propia empresa. Gasta 2 llamadas más a Gemini y unos 15-30 s. Se apaga con `MATRIZ_REFUERZO=0`.
- **Sitios oficiales con Firecrawl.** Las páginas de registros, superintendencias y reguladores (`.gob.`, `.gov.`, SCVS, SMV,
  CMF, RUES…) se leen primero con Firecrawl, que entra con su propia infraestructura: la app no hace varias peticiones
  seguidas desde tu IP y el sitio no la bloquea. Sin créditos o sin clave se leen directo, con 2,5 s de pausa por dominio.
  Cada investigación gasta como mucho 6 créditos (`FIRECRAWL_POR_BLOQUE`) y el equipo, 900 al mes (`FIRECRAWL_TOPE_MES`).
  La nota de cada resultado dice cuántos gastó.
- **Nombres que no son empresas** («accionistas nacionales», «varios») se descartan como casa matriz.
- **Matriz propia.** Si después de las dos pasadas no se halla una controlante, se anota la propia empresa como casa
  matriz (así lo hace el equipo en su Excel) y queda **por revisar**: la observación pide verificar la nómina de
  accionistas en EMIS o en la Superintendencia de Compañías. Con `MATRIZ_PROPIA=0` se deja «No encontrado». En la
  medición contra el Excel de referencia esta regla acertó pocas veces (casi todas las empresas medidas tenían una
  controlante real que la web no muestra), por eso nunca pasa como dato confirmado.

**Tiempos.** Las consultas se buscan en lotes de 3 a la vez, las páginas se leen a la vez con un tope de
`LECTURA_MAX_S` (30 s por defecto: la que no alcanza se queda con el resumen del buscador) y ninguna llamada a Gemini puede pasar de
`GEMINI_TOTAL_S` (120 s) contando reintentos y respaldos.

**Medir.** `herramientas/benchmark_rendimiento.py` mide tiempos reales y `herramientas/evaluar_contra_referencia.py` compara
los resultados con un Excel completo (déjalo en `referencia/GESTION_UNIVERSO.xlsx`; esa carpeta no se sube a git).

## Contactos desde un archivo de Apollo

En **Contactos → Desde archivo de Apollo** se sube el `.csv` que se descarga directo de Apollo (con todas sus
columnas) con los contactos ya elegidos. Salen todos, en el orden del archivo, con las 18 columnas de la hoja
Contactos, AREA y ROLE clasificados y Salesforce en blanco; no se filtra nada. Antes de generar se escribe la
razón social y el RUC de cada empresa (las ya trabajadas vienen llenas). Sale para copiar o como Excel.
No gasta créditos.

## Guías de investigación (las «skills» del agente)

En `guias/` hay un `.md` por investigación (perfil, grupo, infra), por país y por sector. Dicen dónde
buscar (consultas `site:` a SMV, Supersociedades, CMF, COES, XM…) y qué reglas seguir (p. ej. qué entra en
Infraestructura). Se aplican solas según el país y la industria de la empresa. Para mejorar un país o un
sector se edita el `.md` y se reinicia la app; no hace falta tocar código. Detalles en `guias/README.md`.

## Para desarrollar

```powershell
pip install -r requirements-dev.txt
pytest
```

Las pruebas no usan red ni Gemini. Con `TEST_DATABASE_URL=postgresql://…` corren contra Postgres.

```
run.py              arranca la app en tu computador
diagnostico.py      prueba los modelos de tu clave y la búsqueda
server/main.py      API web (FastAPI)
server/auth.py      perfiles y modo administrador
server/jobs.py      cola de investigaciones en segundo plano (por turnos)
core/columnas.py    columnas de cada hoja tal como las dejó el administrador
web/                la página: index.html, app.css, app.js (Alpine.js y la fuente Public Sans incluidas)
core/pipeline.py    buscar → extraer → verificar → caché (aquí están los prompts)
core/schemas.py     columnas exactas de cada hoja
core/fields.py      qué datos pedir en cada investigación
core/llm.py         Gemini: pausas, reintentos, respaldo si está saturado, conteo de tokens
core/search.py      buscadores (DuckDuckGo, Tavily, Exa, Firecrawl) y lectura en capas (directa, Jina, Firecrawl)
core/guias.py       carga las guías de guias/ (consultas dirigidas y reglas por país, sector e investigación)
guias/              las guías en .md: se editan sin tocar código
core/db.py          base de datos (SQLite o Postgres) con migración automática
core/export.py      copiar a Excel, .xlsx y CSV
render.yaml         publicación en Render
```
