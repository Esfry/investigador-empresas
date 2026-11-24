# Guías de investigación (las «skills» del agente)

Cada archivo `.md` de esta carpeta le enseña al agente dónde buscar y qué reglas seguir. Se aplican solos:

| Carpeta | Cuándo se aplica | Qué aporta |
|---|---|---|
| `investigaciones/` | Siempre, según la investigación (`perfil`, `grupo`, `infra`) | Alcance y criterios: qué entra y qué no |
| `paises/` | Si el país de la empresa coincide con `claves` | Registros oficiales, formato de identificación, consultas `site:` |
| `sectores/` | Si la industria coincide con `claves` | Reguladores y fuentes del sector |

Para mejorar la búsqueda de un país o sector **no hace falta tocar código**: edita o agrega un `.md` y reinicia la app.

## Formato

```
---
nombre: Perú
claves: peru, perú
---
## Consultas
- perfil: "{id}" "{nombre}"
- propiedad: "{corto}" accionistas site:smv.gob.pe
- infra@energ: "{nombre}" site:coes.org.pe
## Guía
Texto que lee el modelo.
```

- Bloques de consulta: `perfil` (registro), `propiedad` (quién es el dueño), `matriz` (segunda pasada sobre la casa matriz
  directa: registros oficiales), `grupo` (filiales), `infra`.
- `@palabra` limita la consulta a empresas cuyo país o industria contienen esa palabra (p. ej. `@energ`, `@peru`).
- Variables: `{nombre}`, `{corto}` (sin S.A., S.A.C.…), `{matriz}` (casa matriz directa), `{pais}`, `{id}`. Si una variable está vacía, la consulta se salta.
- Se usan como máximo **2 consultas de guías por investigación** (van primero), para no gastar de más la cuota del buscador.
- Las consultas con `site:` que no traen nada no se repiten en los buscadores de pago (Tavily, Exa, Firecrawl).
