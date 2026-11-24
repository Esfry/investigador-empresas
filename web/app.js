/* Investigador de empresas — lógica de la página (Alpine.js). */

// Debe coincidir con VERSION en server/main.py. Si no, el servidor sigue corriendo código viejo.
const VERSION_WEB = "2.8";
// Huella de esta copia de la página (la pone el servidor en el enlace a app.js). Si el servidor publica
// otra, la página abierta pide recargar.
const BUILD_WEB = (() => { try { return new URL(document.currentScript.src).searchParams.get("v") || ""; } catch { return ""; } })();
const COLORES = ["#0e4b5a", "#7a4e9e", "#a86b12", "#2f7d5b", "#a23b3b", "#3d5a99"];
const CLAVE_PRINCIPAL = { perfil: "nombre", grupo: "nombre", infra: "nombre_infra" };
// Cómo se titula cada grupo de campos en cada investigación.
const GRUPOS = {
  perfil: { empresa: "Empresa del plan comercial" },
  grupo: { empresa: "Empresa del plan comercial", matriz: "Casa matriz directa (N+1)", global: "Casa matriz global" },
  infra: { empresa: "Casa matriz directa" },
};
const ESTADOS = {
  en_cola: "En cola", corriendo: "Investigando", listo: "Listo", error: "Con error",
  cancelado: "Cancelada", interrumpido: "Interrumpida",
};
const VEREDICTOS = { confirmado: "Verificado", dudoso: "Por revisar", no_soportado: "Sin respaldo", descartada: "Descartado" };

async function api(ruta, { metodo = "GET", datos } = {}) {
  const opciones = { method: metodo, credentials: "same-origin", headers: { "X-Requested-With": "investigador" } };
  if (datos !== undefined) {
    opciones.headers["Content-Type"] = "application/json";
    opciones.body = JSON.stringify(datos);
  }
  let r;
  try {
    r = await fetch(ruta, opciones);
  } catch {
    throw Object.assign(new Error("No hay conexión con el servidor. Si está alojado, puede estar despertando: espera un minuto."), { estado: 0 });
  }
  const cuerpo = await r.json().catch(() => ({}));
  if (!r.ok) {
    let msg = typeof cuerpo.detail === "string" ? cuerpo.detail : "Revisa los datos e intenta de nuevo.";
    if (r.status >= 500 && typeof cuerpo.detail !== "string") msg = "El servidor tuvo un problema. Intenta de nuevo.";
    throw Object.assign(new Error(msg), { estado: r.status });
  }
  return cuerpo;
}

function urlSegura(u) {
  return typeof u === "string" && /^https?:\/\//i.test(u) ? u : null;
}

function dominio(u) {
  try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; }
}

function normal(s) { return String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase(); }
function ctVacio() {
  return { datos: null, cargando: false, texto: "", pendientes: [], sinLinkedin: [], leyendo: false,
           pais: leerLocal("ct-pais", "Ecuador"), paisContactos: leerLocal("ct-pais-contactos", "Ecuador"), vista: "actual", lotes: [], loteAbierto: null, dlgLote: null,
           abierto: null, marcados: [], buscando: "", confirmando: false, q: "", soloRec: true, elegir: null, guardado: "",
           exportSel: null, copiando: false, ajustes: { tope_dia: 100, solo_admin: false, precio_credito: 0 } };
}
function csvVacio() {
  return { texto: "", nombre: "", empresas: [], filas: 0, columnas: 0, sinEstado: false, leyendo: false, trabajando: false,
           encabezados: false, vista: null };
}
function tablaVacia() { return { texto: "", empresas: [], avisos: [], leyendo: false, origen: "" }; }

function leerLocal(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } }
function guardarLocal(k, v) { try { localStorage.setItem(k, v); } catch { /* sin almacenamiento */ } }

document.addEventListener("alpine:init", () => {
  Alpine.data("app", () => ({
    // sesión
    cargando: true, perfiles: [], usuario: null, config: null, modelos: { modelo: "", modelo_verif: "" },
    claveGemini: true, claveApollo: true, entrando: null, servidorViejo: false, versionNueva: false,
    // modo administrador (solo el perfil admin, con contraseña)
    admin: false, puedeAdmin: false, adminConfigurado: true,
    dlgAdmin: { abierto: false, clave: "", error: "", enviando: false },
    // navegación
    vista: "nueva", paso: 1, bloqueId: null,
    // formulario
    modo: "una", datos: {}, tabla: tablaVacia(), forzar: false, lanzando: false,
    // trabajo abierto
    editMatriz: {},      // borradores de «Es otra» (casa matriz que la persona escribe) por empresa
    guardandoMatriz: false,
    trabajo: null, sondeo: null, filtro: "todas", busqueda: "", seleccion: null, vistaRes: null,
    exp: { dudosas: true, ia: true, encabezados: false }, copiando: false,
    // otras vistas
    hist: { ambito: "mios", lista: [], cargando: false, bloque: "todas", q: "", sel: [] },
    consumo: null,
    ajustes: { modelos: [], cargandoModelos: false, modelo: "", modelo_verif: "", limites: { tokens: 0, llamadas: 0 },
               admin: null, hoja: "perfil", cols: [], colsCambiadas: false, guardando: false },
    // contactos (Apollo)
    ct: ctVacio(),
    csv: csvVacio(),
    toasts: [], tema: leerLocal("tema", "auto"),

    async init() {
      this.aplicarTema();
      try {
        const est = await api("/api/estado");
        if (this.esOtraVersion(est)) { this.versionNueva = true; return; }
        if (est.version !== VERSION_WEB) {
          this.servidorViejo = true;
          return;
        }
        this.perfiles = est.perfiles;
        this.claveGemini = est.clave_gemini;
        if (est.sesion) await this.cargarSesion();
      } catch (e) {
        this.avisar(e.message, true);
      } finally {
        this.cargando = false;
      }
      setInterval(() => { if (this.usuario) this.cargarConsumo(); }, 60000);
      setInterval(() => this.revisarVersion(), 60000);
      window.addEventListener("focus", () => this.revisarVersion());
      try {                                 // lo que estaba pegado en Contactos antes de recargar
        const texto = sessionStorage.getItem("ct-texto");
        if (texto) { sessionStorage.removeItem("ct-texto"); this.ct.texto = texto; this.leerEmpresasCt(); }
      } catch { /* sin almacenamiento */ }
    },
    esOtraVersion(est) { return !!(est.build && BUILD_WEB && est.build !== BUILD_WEB); },
    async revisarVersion() {
      if (this.versionNueva) return;
      try { if (this.esOtraVersion(await api("/api/estado"))) this.versionNueva = true; }
      catch { /* el servidor puede estar publicando: se revisa otra vez en un minuto */ }
    },
    recargar() {
      try { if (this.ct.texto.trim()) sessionStorage.setItem("ct-texto", this.ct.texto); } catch { /* sin almacenamiento */ }
      location.reload();
    },

    async cargarSesion() {
      try {
        const yo = await api("/api/yo");
        this.usuario = yo.usuario; this.admin = yo.admin; this.puedeAdmin = yo.puede_admin;
        this.adminConfigurado = yo.admin_configurado; this.modelos = yo.modelos; this.claveGemini = yo.clave_gemini;
        this.claveApollo = yo.clave_apollo;
        this.config = await api("/api/config");
        this.cargarConsumo();
      } catch (e) {
        if (e.estado !== 401) throw e;
        this.usuario = null;
      }
    },

    // ---------------------------------------------------------- utilidades
    avisar(texto, error = false) {
      const id = Date.now() + Math.random();
      this.toasts.push({ id, texto, error });
      setTimeout(() => { this.toasts = this.toasts.filter(t => t.id !== id); }, error ? 7000 : 3500);
    },
    aplicarTema() {
      if (this.tema === "auto") document.documentElement.removeAttribute("data-tema");
      else document.documentElement.setAttribute("data-tema", this.tema);
      guardarLocal("tema", this.tema);
    },
    iniciales(n) { return (n || "?").split(/\s+/).map(p => p[0]).join("").slice(0, 2).toUpperCase(); },
    colorDe(n) { const i = Math.max(0, this.perfiles.findIndex(p => p.nombre === n)); return COLORES[i % COLORES.length]; },
    miles(x) { return Number(x || 0).toLocaleString("es-CO"); },
    corto(x) {
      x = Number(x || 0);
      if (x >= 1e6) return (x / 1e6).toLocaleString("es-CO", { maximumFractionDigits: 1 }) + " M";
      if (x >= 1e3) return (x / 1e3).toLocaleString("es-CO", { maximumFractionDigits: 1 }) + " k";
      return String(x);
    },
    hora(iso) { try { return new Date(iso).toLocaleTimeString("es-CO", { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }); } catch { return ""; } },
    fecha(iso) {
      try {
        const d = new Date(iso), hoy = new Date();
        const mismoDia = d.toDateString() === hoy.toDateString();
        const h = d.toLocaleTimeString("es-CO", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
        return mismoDia ? "hoy a las " + h : d.toLocaleDateString("es-CO", { day: "numeric", month: "short" }).replace(".", "") + " a las " + h;
      } catch { return iso; }
    },
    textoEstado(e) { return ESTADOS[e] || e; },
    textoVeredicto(v) { return VEREDICTOS[v] || v; },
    urlSegura, dominio,

    // ---------------------------------------------------------- ingreso (sin contraseña)
    async elegirPerfil(n) {
      if (this.entrando) return;
      this.entrando = n;
      try {
        await api("/api/ingresar", { metodo: "POST", datos: { usuario: n } });
        await this.cargarSesion();
        this.vista = "nueva"; this.paso = 1;
      } catch (e) {
        this.avisar(e.message, true);
      } finally {
        this.entrando = null;
      }
    },
    async salir() {
      await api("/api/salir", { metodo: "POST" }).catch(() => {});
      this.detenerSondeo();
      this.usuario = null; this.trabajo = null; this.admin = false; this.ajustes.admin = null; this.ct = ctVacio(); this.csv = csvVacio();
      const est = await api("/api/estado").catch(() => null);
      if (est) this.perfiles = est.perfiles;
    },

    // ---------------------------------------------------------- modo administrador
    abrirAdmin() {
      this.dlgAdmin = { abierto: true, clave: "", error: "", enviando: false };
      this.$nextTick(() => document.getElementById("campo-clave-admin")?.focus());
    },
    async entrarAdmin() {
      this.dlgAdmin.error = ""; this.dlgAdmin.enviando = true;
      try {
        await api("/api/admin/entrar", { metodo: "POST", datos: { clave: this.dlgAdmin.clave } });
        this.dlgAdmin = { abierto: false, clave: "", error: "", enviando: false };
        this.admin = true;
        this.avisar("Modo administrador activo.");
        if (this.vista === "ajustes") this.cargarAjustes();
      } catch (e) {
        this.dlgAdmin.error = e.message; this.dlgAdmin.clave = "";
      } finally {
        this.dlgAdmin.enviando = false;
      }
    },
    async salirAdmin() {
      await api("/api/admin/salir", { metodo: "POST" }).catch(() => {});
      this.admin = false; this.ajustes.admin = null;
      this.avisar("Saliste del modo administrador.");
    },

    // ---------------------------------------------------------- navegación
    ir(vista) {
      this.vista = vista;
      this.seleccion = null;
      if (vista === "historial") this.cargarHistorial();
      if (vista === "contactos") { if (this.ct.vista === "historial") this.cargarLotes(); else this.cargarContactos(); }
      if (vista === "consumo") this.cargarConsumo();
      if (vista === "ajustes") this.cargarAjustes();
      if (vista === "nueva" && !this.trabajo && this.paso === 3) this.paso = 1;
      window.scrollTo({ top: 0 });
    },
    nuevaConsulta() {
      this.detenerSondeo();
      this.trabajo = null; this.seleccion = null; this.paso = 1; this.vista = "nueva";
      this.datos = {}; this.tabla = tablaVacia(); this.forzar = false;
    },

    // ---------------------------------------------------------- paso 1 y 2
    get bloque() { return this.config?.bloques.find(b => b.id === this.bloqueId) || null; },
    elegir(id) {
      if (this.bloqueId !== id) { this.datos = {}; this.tabla = tablaVacia(); }
      this.bloqueId = id; this.paso = 2;
      this.$nextTick(() => { const el = document.querySelector("[data-primer-campo]"); el && el.focus(); });
    },
    campos(grupo) { return (this.bloque?.campos || []).filter(c => c.grupo === grupo); },
    tituloGrupo(g) { return GRUPOS[this.bloqueId]?.[g] || ""; },
    pide(b) {
      const quien = { perfil: "la empresa del plan comercial", grupo: "la empresa del plan comercial y su casa matriz directa",
                      infra: "la casa matriz directa" }[b.id];
      return `nombre, país e identificación de ${quien}` + (b.id === "grupo" ? "; la casa matriz global es opcional" : "")
        + (b.id === "infra" ? "; la industria es opcional" : "");
    },
    encabezadosTabla(necesarios) {
      const b = this.bloque; if (!b) return [];
      const esNecesario = c => c.obligatorio || c.grupo === "empresa" || (b.matriz_es_clave && c.grupo === "matriz");
      return b.campos.filter(c => c.key !== "industria" && esNecesario(c) === necesarios)
        .concat(necesarios ? [] : b.campos.filter(c => c.key === "industria")).map(c => c.encabezado);
    },
    empresaDelFormulario() {
      const d = this.datos, v = k => (d[k] || "").trim();
      return { nombre: v("nombre"), pais: v("pais"), id_tipo: v("tipo_id"), id_num: v("numero_id"), industria: v("industria"),
               matriz: v("matriz"), pais_matriz: v("pais_matriz"), id_tipo_matriz: v("tipo_id_matriz"), id_matriz: v("id_matriz"),
               matriz_global: v("matriz_global"), pais_matriz_global: v("pais_matriz_global"),
               id_tipo_matriz_global: v("tipo_id_matriz_global"), id_matriz_global: v("id_matriz_global") };
    },
    get empresasListas() {
      if (this.modo === "varias") return this.tabla.empresas;
      const e = this.empresaDelFormulario();
      return e.nombre && e.pais ? [e] : [];
    },
    get faltaMatriz() { return this.bloque?.matriz_es_clave && this.empresasListas.some(e => !e.matriz); },
    get llamadasEstimadas() { return this.empresasListas.length * 2; },
    leerTablaLuego() {
      clearTimeout(this._tTabla);
      this._tTabla = setTimeout(() => this.leerTabla(), 450);
    },
    async leerTabla() {
      if (!this.tabla.texto.trim()) { this.tabla.empresas = []; this.tabla.avisos = []; return; }
      this.tabla.leyendo = true; this.tabla.origen = "";
      try {
        const r = await api("/api/tabla", { metodo: "POST", datos: { bloque: this.bloqueId, texto: this.tabla.texto } });
        this.tabla.empresas = r.empresas; this.tabla.avisos = r.avisos;
      } catch (e) {
        this.tabla.avisos = [e.message]; this.tabla.empresas = [];
      } finally {
        this.tabla.leyendo = false;
      }
    },
    async investigar() {
      if (!this.empresasListas.length || this.lanzando) return;
      this.lanzando = true;
      try {
        const r = await api("/api/trabajos", { metodo: "POST", datos: { bloque: this.bloqueId, empresas: this.empresasListas, forzar: this.forzar } });
        await this.abrirTrabajo(r.id);
      } catch (e) {
        this.avisar(e.message, true);
      } finally {
        this.lanzando = false;
      }
    },

    // ---------------------------------------------------------- paso 3: trabajo
    async abrirTrabajo(id) {
      this.detenerSondeo();
      this.seleccion = null; this.filtro = "todas"; this.busqueda = ""; this.vistaRes = null;
      this.vista = "nueva"; this.paso = 3;
      await this.refrescarTrabajo(id);
      if (this.activo) this.sondeo = setInterval(() => this.refrescarTrabajo(id), 1500);
      window.scrollTo({ top: 0 });
    },
    async refrescarTrabajo(id) {
      try {
        const t = await api(`/api/trabajos/${encodeURIComponent(id)}`);
        const antes = this.trabajo?.estado;
        this.trabajo = t; this.bloqueId = t.bloque;
        if (!this.activo) {
          this.detenerSondeo();
          if (antes && antes !== t.estado) {
            this.cargarConsumo();
            if (t.estado === "listo") this.avisar(`Listo: ${this.filas.length} ${this.filas.length === 1 ? "fila" : "filas"}.`);
          }
        }
      } catch (e) {
        this.detenerSondeo();
        this.avisar(e.message, true);
      }
    },
    detenerSondeo() { if (this.sondeo) { clearInterval(this.sondeo); this.sondeo = null; } },
    get activo() { return this.trabajo && ["en_cola", "corriendo"].includes(this.trabajo.estado); },
    get porcentaje() {
      const t = this.trabajo; if (!t || !t.total) return 0;
      return Math.round(100 * (t.hechos + (t.estado === "corriendo" ? 0.4 : 0)) / t.total);
    },
    get bitacora() { return (this.trabajo?.progreso || []).slice(-40).reverse(); },
    async continuar() {
      try {
        await api(`/api/trabajos/${this.trabajo.id}/reanudar`, { metodo: "POST" });
        await this.abrirTrabajo(this.trabajo.id);
        this.avisar("Sigue desde la empresa donde se cortó. Lo ya terminado no se repite.");
      } catch (e) { this.avisar(e.message, true); }
    },
    async repetir() {
      const n = this.trabajo.total;
      if (!confirm(`Se buscará de nuevo en la web ${n === 1 ? "esta empresa" : `estas ${n} empresas`}, sin usar lo guardado, y gastará cuota de Gemini. ¿Seguir?`)) return;
      try {
        const r = await api(`/api/trabajos/${this.trabajo.id}/repetir`, { metodo: "POST", datos: { forzar: true } });
        await this.abrirTrabajo(r.id);
      } catch (e) { this.avisar(e.message, true); }
    },
    async cancelar() {
      try { await api(`/api/trabajos/${this.trabajo.id}/cancelar`, { metodo: "POST" }); this.avisar("Se cancelará al terminar la empresa en curso."); }
      catch (e) { this.avisar(e.message, true); }
    },
    get filas() {
      if (!this.trabajo) return [];
      return this.trabajo.resultados.flatMap(r => r.filas.map(f => ({ ...f, _empresa: r.empresa.nombre })));
    },
    get descartadas() {
      if (!this.trabajo) return [];
      return this.trabajo.resultados.flatMap(r => r.descartadas.map(d => ({ ...d, _empresa: r.empresa.nombre })));
    },
    get usoTrabajo() {
      const u = { llamadas: 0, tokens: 0 };
      (this.trabajo?.resultados || []).forEach(r => { u.llamadas += r.uso.llamadas; u.tokens += r.uso.tokens; });
      return u;
    },
    get avisosTrabajo() {
      return (this.trabajo?.resultados || []).flatMap(r => [
        ...r.avisos.map(t => ({ tipo: "aviso", texto: `${r.empresa.nombre}: ${t}` })),
        ...r.notas.map(t => ({ tipo: "info", texto: `${r.empresa.nombre}: ${t}` })),
      ]);
    },
    get desdeCache() { return (this.trabajo?.resultados || []).filter(r => r.origen === "cache").length; },
    contar(f) {
      if (f === "todas") return this.filas.length;
      if (f === "descartadas") return this.descartadas.length;
      return this.filas.filter(x => x._verificacion === f).length;
    },
    get filasVisibles() {
      let lista = this.filtro === "descartadas"
        ? this.descartadas.map(d => ({ ...d, _verificacion: "descartada" }))
        : this.filtro === "todas" ? this.filas : this.filas.filter(x => x._verificacion === this.filtro);
      const q = this.busqueda.trim().toLowerCase();
      if (q) lista = lista.filter(f => Object.entries(f).some(([k, v]) => !k.startsWith("_c") && typeof v === "string" && v.toLowerCase().includes(q)));
      return lista;
    },
    principal(f) { return f[CLAVE_PRINCIPAL[this.trabajo?.bloque]] || f.nombre_infra || f.nombre || f.razon_social || "(sin nombre)"; },
    get etiquetaPrincipal() {
      const clave = CLAVE_PRINCIPAL[this.trabajo?.bloque];
      return (this.trabajo?.columnas || []).find(c => c.key === clave)?.label || "Nombre";
    },
    get haySugeridas() { return (this.trabajo?.columnas || []).some(c => c.sugerida); },
    get columnasTabla() {
      // En pantalla van primero los datos que encontró la investigación; luego los que vienen de tu entrada.
      // (El Excel y el copiado conservan el orden exacto de la hoja.)
      const clave = CLAVE_PRINCIPAL[this.trabajo?.bloque];
      const cols = (this.trabajo?.columnas || []).filter(c => c.key !== clave && c.key !== "fuentes");
      const dest = this.trabajo?.destacadas || [];
      return [...cols.filter(c => dest.includes(c.key)), ...cols.filter(c => !dest.includes(c.key))];
    },
    // vista de fichas: cada fila como una tarjeta con todos sus campos (mejor para Perfilamiento y en el celular)
    get vistaResultados() {
      if (this.vistaRes) return this.vistaRes;
      return this.trabajo?.bloque === "perfil" || window.innerWidth < 700 ? "fichas" : "tabla";
    },
    camposFicha(f) {
      return (this.trabajo?.columnas || []).map(c => {
        const d = f._campos_detalle?.[c.key];
        return { ...c, valor: f[c.key], revisar: d && d.veredicto === "dudoso" ? d.motivo || "por revisar" : "" };
      });
    },

    // Casa matriz asumida por el Perfilamiento («la propia empresa», por revisar): la persona confirma o escribe la real
    // antes de copiar, descargar o seguir con Grupo empresarial / Infraestructura. Solo aplica al empezar por Perfilamiento.
    claveMatriz(f) { return normal(f.nombre || f.razon_social || ""); },
    get filasMatriz() {
      const t = this.trabajo;
      if (!t || t.bloque !== "perfil" || this.activo) return [];
      return this.filas.filter(f => f._campos_detalle?.matriz?.propia || f._campos_detalle?.matriz?.origen === "persona");
    },
    get pendientesMatriz() { return this.filasMatriz.filter(f => f._campos_detalle?.matriz?.propia); },
    get matrizSinConfirmar() { return this.pendientesMatriz.length > 0; },
    matrizDePersona(f) { return f._campos_detalle?.matriz?.origen === "persona" ? f._campos_detalle.matriz : null; },
    editandoMatriz(f) { return this.editMatriz[this.claveMatriz(f)] || null; },
    abrirOtraMatriz(f) {
      const previa = this.matrizDePersona(f) && !this.matrizDePersona(f).propia_confirmada;
      this.editMatriz = { ...this.editMatriz, [this.claveMatriz(f)]: {
        matriz: previa ? f.matriz : "", pais: previa && f.pais_matriz !== "No encontrado" ? f.pais_matriz : "",
        id_num: previa && f.id_matriz !== "No encontrado" ? f.id_matriz : "" } };
    },
    cancelarOtraMatriz(f) { const m = { ...this.editMatriz }; delete m[this.claveMatriz(f)]; this.editMatriz = m; },
    async enviarMatriz(f, datos) {
      this.guardandoMatriz = true;
      try {
        await api(`/api/trabajos/${encodeURIComponent(this.trabajo.id)}/matriz`, { metodo: "POST", datos: { empresa: f.nombre, ...datos } });
        this.cancelarOtraMatriz(f);
        await this.refrescarTrabajo(this.trabajo.id);
        this.avisar("Casa matriz guardada en el resultado.");
      } catch (e) { this.avisar(e.message || "No pude guardar la casa matriz.", true); }
      finally { this.guardandoMatriz = false; }
    },
    confirmarPropia(f) { return this.enviarMatriz(f, { propia: true }); },
    guardarOtraMatriz(f) {
      const c = this.editandoMatriz(f); if (!c) return;
      if (!(c.matriz || "").trim() || !(c.pais || "").trim()) { this.avisar("Escribe el nombre y el país de la casa matriz.", true); return; }
      return this.enviarMatriz(f, { propia: false, matriz: c.matriz.trim(), pais: c.pais.trim(), id_num: (c.id_num || "").trim() });
    },
    exigirMatriz(ev) {
      if (!this.matrizSinConfirmar) return false;
      ev?.preventDefault?.();
      this.avisar("Primero confirma la casa matriz de las empresas marcadas (es la propia empresa u otra).", true);
      return true;
    },

    // siguiente investigación con los mismos datos (Perfilamiento → Grupo / Infraestructura; Grupo → Infraestructura)
    get siguientes() {
      const t = this.trabajo;
      if (!t || this.activo || !t.resultados?.length) return [];
      const infra = { id: "infra", titulo: "Infraestructura de su casa matriz directa", desc: "Plantas, centrales, subestaciones, almacenes y puertos de la casa matriz." };
      if (t.bloque === "perfil") return [
        { id: "grupo", titulo: "Grupo empresarial", desc: "Las filiales de su casa matriz directa, con la matriz que encontró este Perfilamiento." },
        { ...infra, titulo: "Infraestructura de sus casas matrices" }];
      if (t.bloque === "grupo") return [infra];
      return [];
    },
    valorSeguro(f, c) {
      const v = f[c];
      if (!v || v === "No encontrado") return "";
      const d = f._campos_detalle?.[c];
      return d && d.veredicto !== "confirmado" ? "" : v;
    },
    siguiente(destino) {
      if (this.exigirMatriz()) return;
      const t = this.trabajo; const empresas = []; const vistos = new Set(); let omitidas = 0;
      const agregar = e => { const k = normal(e.nombre).trim(); if (!k || vistos.has(k)) return; vistos.add(k); empresas.push(e); };
      if (t.bloque === "perfil") {
        for (const f of this.filas) {
          const v = c => this.valorSeguro(f, c);
          const det = f._campos_detalle || {};
          const ok = c => det[c]?.veredicto === "confirmado" ? det[c].valor : "";
          const m = { matriz: v("matriz"), pais: v("pais_matriz"), tipo: v("tipo_id_matriz"), id: v("id_matriz") };
          if (destino === "grupo") {
            agregar({ nombre: f.nombre, pais: f.pais, id_tipo: v("tipo_id"), id_num: v("numero_id"), matriz: m.matriz,
                      pais_matriz: m.pais, id_tipo_matriz: m.tipo, id_matriz: m.id,
                      matriz_global: ok("matriz_global"), pais_matriz_global: ok("pais_matriz_global") });
          } else if (m.matriz) {
            agregar({ nombre: m.matriz, pais: m.pais, id_tipo: m.tipo, id_num: m.id });
          } else omitidas++;
        }
      } else {
        for (const r of t.resultados) {
          const e = r.empresa, m = !!e.matriz;
          agregar({ nombre: m ? e.matriz : e.nombre, pais: m ? e.pais_matriz : e.pais,
                    id_tipo: m ? e.id_tipo_matriz : e.id_tipo, id_num: m ? e.id_matriz : e.id_num });
        }
      }
      if (!empresas.length) { this.avisar("Ninguna empresa tiene casa matriz verificada para seguir con Infraestructura.", true); return; }
      const avisos = omitidas ? [`${omitidas} ${omitidas === 1 ? "empresa no tiene" : "empresas no tienen"} casa matriz verificada y no se incluyeron.`] : [];
      this.detenerSondeo();
      this.trabajo = null; this.seleccion = null; this.bloqueId = destino; this.modo = "varias"; this.forzar = false;
      this.tabla = { ...tablaVacia(), empresas, avisos,
                     origen: `Cargadas desde ${this.nombreBloque(t.bloque)} «${t.titulo}». Solo pasé datos verificados: lo que estaba por revisar quedó en blanco.` };
      this.paso = 2; this.vista = "nueva";
      window.scrollTo({ top: 0 });
    },

    valor(v) { return v === undefined || v === null || v === "" ? "—" : v; },
    abrirFila(f) { this.seleccion = f; this.$nextTick(() => document.getElementById("cerrar-expediente")?.focus()); },
    get evidencias() {
      const f = this.seleccion; if (!f) return [];
      if (f._campos_detalle) {
        return Object.entries(f._campos_detalle).map(([campo, d]) => ({
          titulo: (this.trabajo.columnas.find(c => c.key === campo)?.label) || (campo === "matriz_global" ? "Matriz global" : campo),
          valor: d.valor, cita: d.cita, url: d.url, veredicto: d.veredicto, motivo: d.motivo,
        }));
      }
      return [{ titulo: "Respaldo", valor: "", cita: f._cita, url: f._fuente, veredicto: f._verificacion, motivo: f._motivo }];
    },
    urlExportar(formato) {
      const t = this.trabajo; if (!t) return "#";
      const q = new URLSearchParams({ formato, dudosas: +this.exp.dudosas, ia: +this.exp.ia, encabezados: +this.exp.encabezados });
      return `/api/trabajos/${encodeURIComponent(t.id)}/exportar?${q}`;
    },
    async copiar() {
      if (this.exigirMatriz()) return;
      this.copiando = true;
      try {
        const r = await api(this.urlExportar("tsv"));
        await this.alPortapapeles(r.texto);
        this.avisar(`Copiadas ${r.filas} filas. Pégalas en la primera celda libre de la hoja «${this.trabajo.hoja}».`);
      } catch (e) {
        this.avisar(e.message || "No pude copiar. Usa «Descargar Excel».", true);
      } finally {
        this.copiando = false;
      }
    },
    async alPortapapeles(texto) {
      if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(texto); return; }
      const ta = document.createElement("textarea");
      ta.value = texto; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      const ok = document.execCommand("copy"); document.body.removeChild(ta);
      if (!ok) throw new Error("El navegador no dejó copiar. Usa «Descargar Excel».");
    },

    // ---------------------------------------------------------- historial
    async cargarHistorial() {
      this.hist.cargando = true;
      try { this.hist.lista = (await api(`/api/trabajos?ambito=${this.hist.ambito}`)).trabajos; }
      catch (e) { this.avisar(e.message, true); }
      finally { this.hist.cargando = false; }
    },
    get histFiltrada() {
      const q = normal(this.hist.q).trim();
      return this.hist.lista.filter(t => (this.hist.bloque === "todas" || t.bloque === this.hist.bloque)
        && (!q || normal(`${t.titulo} ${t.usuario} ${(t.empresas || []).join(" ")}`).includes(q)));
    },
    get histExportables() { return this.histFiltrada.filter(t => t.filas > 0); },
    marcado(id) { return this.hist.sel.includes(id); },
    marcar(id) { this.hist.sel = this.marcado(id) ? this.hist.sel.filter(x => x !== id) : [...this.hist.sel, id]; },
    get todasMarcadas() { const l = this.histExportables; return l.length > 0 && l.every(t => this.marcado(t.id)); },
    marcarTodas() {
      const ids = this.histExportables.map(t => t.id);
      this.hist.sel = this.todasMarcadas ? this.hist.sel.filter(x => !ids.includes(x)) : [...new Set([...this.hist.sel, ...ids])];
    },
    get urlExcelVarios() { return "/api/exportar?" + new URLSearchParams({ ids: this.hist.sel.join(","), dudosas: 1, ia: 1 }); },
    get resumenSeleccion() {
      const sel = this.hist.lista.filter(t => this.marcado(t.id));
      const filas = sel.reduce((a, t) => a + t.filas, 0);
      const hojas = [...new Set(sel.map(t => t.bloque))].length;
      return `${sel.length} ${sel.length === 1 ? "investigación" : "investigaciones"} · ${filas} filas · ${hojas} ${hojas === 1 ? "hoja" : "hojas"}`;
    },
    nombreBloque(id) { return this.config?.bloques.find(b => b.id === id)?.nombre || id; },

    // ---------------------------------------------------------- consumo
    async cargarConsumo() {
      try { this.consumo = await api("/api/consumo"); } catch { /* el indicador puede esperar */ }
    },
    proporcion(valor, limite) { return limite > 0 ? Math.min(100, Math.round(100 * valor / limite)) : 0; },
    claseBarra(valor, limite) { const p = this.proporcion(valor, limite); return p >= 100 ? "llena" : p >= 80 ? "alta" : ""; },
    get reinicioTexto() {
      const s = this.consumo?.segundos_para_reinicio; if (s == null) return "";
      const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
      return h ? `${h} h ${m} min` : `${m} min`;
    },
    get maxPersona() { return Math.max(1, ...(this.consumo?.por_usuario || []).map(p => p.tokens)); },

    // ---------------------------------------------------------- ajustes
    async cargarAjustes() {
      this.ajustes.modelo = this.modelos.modelo; this.ajustes.modelo_verif = this.modelos.modelo_verif;
      await this.cargarConsumo();
      if (this.consumo) {
        this.ajustes.limites = { ...this.consumo.limites };
        const a = this.consumo.apollo;
        this.ct.ajustes = { tope_dia: a.tope_dia, solo_admin: a.solo_admin, precio_credito: a.precio_credito };
      }
      if (this.admin) {
        try { this.ajustes.admin = await api("/api/admin"); this.verHoja(this.ajustes.hoja); }
        catch (e) { if (e.estado === 403) this.admin = false; else this.avisar(e.message, true); }
      }
    },
    get listaModelos() {
      const s = new Set([...(this.config?.modelos || []), ...this.ajustes.modelos]);
      if (this.ajustes.modelo) s.add(this.ajustes.modelo);
      if (this.ajustes.modelo_verif) s.add(this.ajustes.modelo_verif);
      return [...s].sort();
    },
    async cargarModelosClave() {
      this.ajustes.cargandoModelos = true;
      try { this.ajustes.modelos = (await api("/api/modelos-clave")).modelos; this.avisar(`${this.ajustes.modelos.length} modelos disponibles para la clave.`); }
      catch (e) { this.avisar(e.message, true); }
      finally { this.ajustes.cargandoModelos = false; }
    },
    async guardarModelos() {
      try { this.modelos = await api("/api/modelos", { metodo: "PUT", datos: { modelo: this.ajustes.modelo, modelo_verif: this.ajustes.modelo_verif } }); this.avisar("Modelo guardado para todo el equipo."); }
      catch (e) { this.avisar(e.message, true); }
    },
    async guardarLimites() {
      try {
        const l = await api("/api/limites", { metodo: "PUT", datos: { tokens: +this.ajustes.limites.tokens || 0, llamadas: +this.ajustes.limites.llamadas || 0 } });
        this.ajustes.limites = l; await this.cargarConsumo(); this.avisar("Cuota guardada para todo el equipo.");
      } catch (e) { this.avisar(e.message, true); }
    },

    // columnas de las hojas (admin)
    verHoja(b) {
      if (this.ajustes.colsCambiadas && b !== this.ajustes.hoja && !confirm("Tienes cambios sin guardar en esta hoja. ¿Descartarlos?")) return;
      this.ajustes.hoja = b;
      this.ajustes.cols = (this.ajustes.admin?.columnas?.[b] || []).map(c => ({ ...c }));
      this.ajustes.colsCambiadas = false;
    },
    letra(i) { let s = "", n = i + 1; while (n > 0) { const r = (n - 1) % 26; s = String.fromCharCode(65 + r) + s; n = Math.floor((n - 1) / 26); } return s; },
    letraDe(i) { const activas = this.ajustes.cols.slice(0, i + 1).filter(c => c.activa).length; return this.ajustes.cols[i].activa ? this.letra(activas - 1) : "–"; },
    get colsActivas() { return this.ajustes.cols.filter(c => c.activa).length; },
    moverCol(i, d) {
      const j = i + d, l = this.ajustes.cols;
      if (j < 0 || j >= l.length) return;
      [l[i], l[j]] = [l[j], l[i]];
      this.ajustes.colsCambiadas = true;
    },
    agregarVacia() {
      let n = 1; const usadas = new Set(this.ajustes.cols.map(c => c.key));
      while (usadas.has(`vacia_${n}`)) n++;
      this.ajustes.cols.push({ key: `vacia_${n}`, label: "", activa: true, original: "", vacia: true });
      this.ajustes.colsCambiadas = true;
      this.$nextTick(() => requestAnimationFrame(() => { const ins = document.querySelectorAll(".editor-cols input[type=text]"); ins[ins.length - 1]?.focus(); }));
    },
    quitarVacia(i) { this.ajustes.cols.splice(i, 1); this.ajustes.colsCambiadas = true; },
    async guardarColumnas() {
      this.ajustes.guardando = true;
      try {
        const datos = { columnas: this.ajustes.cols.map(c => ({ key: c.key, label: (c.label || "").trim(), activa: c.activa })) };
        const r = await api(`/api/admin/columnas/${this.ajustes.hoja}`, { metodo: "PUT", datos });
        this.ajustes.admin.columnas[this.ajustes.hoja] = r.columnas;
        this.ajustes.colsCambiadas = false; this.verHoja(this.ajustes.hoja);
        this.config = await api("/api/config");
        this.avisar(`Columnas de «${this.ajustes.admin.hojas[this.ajustes.hoja]}» guardadas. Ya salen así al copiar y en el Excel.`);
      } catch (e) { this.avisar(e.message, true); }
      finally { this.ajustes.guardando = false; }
    },
    async restaurarColumnas() {
      const hoja = this.ajustes.admin.hojas[this.ajustes.hoja];
      if (!confirm(`¿Volver a las columnas originales de «${hoja}»? Se pierden los cambios y las columnas vacías que agregaste.`)) return;
      try {
        const r = await api(`/api/admin/columnas/${this.ajustes.hoja}/restaurar`, { metodo: "POST" });
        this.ajustes.admin.columnas[this.ajustes.hoja] = r.columnas;
        this.ajustes.colsCambiadas = false; this.verHoja(this.ajustes.hoja);
        this.config = await api("/api/config");
        this.avisar(`«${hoja}» quedó con sus columnas originales.`);
      } catch (e) { this.avisar(e.message, true); }
    },

    // ---------------------------------------------------------- contactos (Apollo)
    async cargarContactos() {
      this.ct.cargando = true;
      try {
        this.ct.datos = await api("/api/contactos");
        const confirmadas = this.ct.datos.empresas.filter(e => e.estado === "confirmada").map(e => e.id);
        // por defecto el archivo final lleva todas las confirmadas; lo que desmarques se respeta
        this.ct.exportSel = this.ct.exportSel === null ? confirmadas
          : [...new Set([...this.ct.exportSel.filter(id => confirmadas.includes(id)), ...confirmadas.filter(id => !this._ctVistas?.has(id))])];
        this._ctVistas = new Set(confirmadas);
        this.claveApollo = this.ct.datos.clave_apollo;
      } catch (e) { this.avisar(e.message, true); }
      finally { this.ct.cargando = false; }
    },
    elegirPaisContactosCt() { guardarLocal("ct-pais-contactos", this.ct.paisContactos); },
    elegirPaisCt() {
      guardarLocal("ct-pais", this.ct.pais);
      this.ct.pendientes.forEach(e => { e._opciones = null; e._error = ""; });
    },
    get ctEmpresas() { return this.ct.datos?.empresas || []; },
    get ctUso() { return this.ct.datos?.uso || this.consumo?.apollo || null; },
    get ctMax() { return this.ct.datos?.max || 15; },
    ctClave(e) { return e.ruc || normal(e.razon_social); },
    ctYaBuscada(e) { return this.ctEmpresas.find(x => (e.ruc && x.ruc === e.ruc) || (!e.ruc && normal(x.razon_social) === normal(e.razon_social))); },
    leerEmpresasLuego() { clearTimeout(this._tCt); this._tCt = setTimeout(() => this.leerEmpresasCt(), 450); },
    async leerEmpresasCt() {
      if (!this.ct.texto.trim()) { this.ct.pendientes = []; this.ct.sinLinkedin = []; return; }
      this.ct.leyendo = true;
      try {
        const r = await api("/api/contactos/leer", { metodo: "POST", datos: { texto: this.ct.texto } });
        this.ct.pendientes = r.empresas; this.ct.sinLinkedin = r.sin_linkedin;
      } catch (e) { this.avisar(e.message, true); }
      finally { this.ct.leyendo = false; }
    },
    agregarEmpresaCt() {
      this.ct.pendientes.push({ razon_social: "", ruc: "", pais: "", web: "", linkedin: "", nombre_busqueda: "", nombres: [], _nueva: true });
      this.$nextTick(() => { const l = document.querySelectorAll(".ct-pendientes input[data-razon]"); l[l.length - 1]?.focus(); });
    },
    quitarPendiente(i) { this.ct.pendientes.splice(i, 1); },
    async buscarEmpresaCt(e, { forzar = false, abrir = true, org = null } = {}) {
      if (!e.razon_social?.trim() || this.ct.buscando) return null;
      this.ct.buscando = this.ctClave(e);
      e._error = "";
      try {
        const datos = { razon_social: e.razon_social, ruc: e.ruc || "", pais: this.ct.pais || "", pais_contactos: this.ct.paisContactos || "", web: e.web || "",
                        linkedin: e.linkedin || "", nombre_busqueda: e.nombre_busqueda || "", nombres: e.nombres || [], forzar };
        if (org) Object.assign(datos, { org_id: org.id, org_nombre: org.nombre || "", org_dominio: org.dominio || "", org_linkedin: org.linkedin || "" });
        const r = await api("/api/contactos/buscar", { metodo: "POST", datos });
        if (r.elegir) {                    // varias empresas parecidas en Apollo: la persona elige
          e._opciones = r.opciones; e._probados = r.probados;
          if (abrir) this.ct.elegir = { empresa: e, opciones: r.opciones, probados: r.probados };
          return null;
        }
        e._opciones = null;
        this.ct.pendientes = this.ct.pendientes.filter(x => this.ctClave(x) !== this.ctClave(e));
        if (r.copiada_de) this.avisar(`«${r.razon_social}» ya se trabajó en el grupo «${r.copiada_de}»: la traje de ahí con su selección, sin consultar Apollo. Lo ya pagado no se cobra otra vez.`);
        if (r.ya_revelados_apollo) this.avisar(`«${r.razon_social}»: ${r.ya_revelados_apollo} contacto(s) ya estaban revelados en tu cuenta de Apollo. Salen primero (si cumplen el cargo), como «Ya pagado» y sin gastar créditos.`);
        if (r.aviso_cruce) this.avisar(`${r.razon_social}: ${r.aviso_cruce}`, true);
        if (r.existente && !forzar) this.avisar(`«${r.razon_social}» ya estaba buscada (${r.estado === "confirmada" ? "confirmada" : "en revisión"}): no volví a consultar Apollo.`);
        if (abrir) this.verContactosDe(r);
        return r;
      } catch (err) {
        e._error = err.message;
        if (abrir) this.avisar(`${e.razon_social}: ${err.message}`, true);
        return null;
      } finally {
        this.ct.buscando = "";
        this.cargarContactos();
      }
    },
    async buscarTodasCt() {
      const lista = this.ct.pendientes.filter(e => e.razon_social?.trim());
      let ok = 0;
      for (const e of lista) { if (await this.buscarEmpresaCt(e, { abrir: false })) ok++; }
      const elegir = this.ct.pendientes.filter(e => e._opciones?.length).length;
      const fallas = this.ct.pendientes.filter(e => e._error).length;
      const partes = [];
      if (ok) partes.push(`${ok} ${ok === 1 ? "empresa buscada" : "empresas buscadas"}`);
      if (elegir) partes.push(`${elegir} para elegir cuál es en Apollo`);
      if (fallas) partes.push(`${fallas} sin encontrar (escribe su nombre en Apollo o su web)`);
      if (partes.length) this.avisar(partes.join(" · ") + ".", !ok);
    },
    abrirElegir(e) { this.ct.elegir = { empresa: e, opciones: e._opciones, probados: e._probados || [] }; },
    async elegirOrgCt(o) {
      const e = this.ct.elegir?.empresa; this.ct.elegir = null;
      if (e) await this.buscarEmpresaCt(e, { org: o });
    },
    noEsNingunaCt() {
      const e = this.ct.elegir?.empresa; this.ct.elegir = null;
      if (e) { e._opciones = null; e._error = "Escribe el nombre como sale en Apollo o LinkedIn, o su sitio web, y busca otra vez."; }
      this.$nextTick(() => document.querySelector(".ct-pendientes input[data-nombre-apollo]")?.focus());
    },
    verContactosDe(r) {
      this.ct.abierto = r; this.ct.q = ""; this.ct.soloRec = true;
      this.ct.marcados = r.estado === "revision" ? [...(r.seleccion || [])] : [];
      this.ct.guardado = r.seleccion_por ? `Selección guardada por ${r.seleccion_por} ${this.fecha(r.seleccion_ts)}` : "";
      window.scrollTo({ top: 0 });
    },
    async abrirContactos(id) {
      try { this.verContactosDe(await api(`/api/contactos/${encodeURIComponent(id)}`)); }
      catch (e) { this.avisar(e.message, true); }
    },
    cerrarContactos() {
      if (this._tSel && this.ct.abierto?.estado === "revision") { clearTimeout(this._tSel); this._tSel = null; this.guardarSeleccion(this.ct.abierto.id, [...this.ct.marcados]); }
      this.ct.abierto = null;
      if (this.ct.loteAbierto) this.abrirLote(this.ct.loteAbierto.lote.id); else this.cargarContactos();
      window.scrollTo({ top: 0 });
    },
    get ctCandidatos() {
      const a = this.ct.abierto; if (!a) return [];
      const q = normal(this.ct.q).trim();
      return a.candidatos.filter(c => (!this.ct.soloRec || c.recomendado || this.ct.marcados.includes(c.id))
        && (!q || normal(`${c.first_name} ${c.cargo} ${c.empresa_apollo}`).includes(q)));
    },
    ctOtraEmpresa(nombre) {         // la persona figura en una empresa con otro nombre: vale la pena mirarla
      const base = this.ct.abierto?.org_info?.nombre;
      return !!(nombre && base && normal(nombre).trim() !== normal(base).trim());
    },
    ctMarcado(id) { return this.ct.marcados.includes(id); },
    ctMarcar(c) {
      if (this.ct.abierto?.lote) return;           // está en el historial: primero se devuelve a Contactos
      if (this.ctMarcado(c.id)) this.ct.marcados = this.ct.marcados.filter(x => x !== c.id);
      else if (this.ct.marcados.length >= this.ctMax) { this.avisar(`Máximo ${this.ctMax} contactos por empresa. Desmarca a alguien primero.`, true); return; }
      else this.ct.marcados = [...this.ct.marcados, c.id];
      this.guardarSeleccionLuego();
    },
    guardarSeleccionLuego() {
      const a = this.ct.abierto; if (!a || a.estado !== "revision") return;
      this.ct.guardado = "Guardando…";
      clearTimeout(this._tSel);
      this._tSel = setTimeout(() => this.guardarSeleccion(a.id, [...this.ct.marcados]), 500);
    },
    async guardarSeleccion(id, ids) {
      try {
        const r = await api(`/api/contactos/${encodeURIComponent(id)}/seleccion`, { metodo: "PUT", datos: { ids } });
        if (this.ct.abierto?.id === id) { this.ct.abierto.seleccion = r.seleccion; this.ct.guardado = "Selección guardada"; }
      } catch (e) {
        if (this.ct.abierto?.id === id) this.ct.guardado = "";
        this.avisar("No pude guardar la selección: " + e.message, true);
      }
    },
    get ctCosto() {
      const a = this.ct.abierto; if (!a) return 0;
      return a.candidatos.filter(c => this.ctMarcado(c.id) && !c.revelado).length;
    },
    plata(creditos) {
      const p = Number(this.ctUso?.precio_credito || 0);
      return p > 0 ? ` (≈ US$ ${(creditos * p).toLocaleString("es-CO", { minimumFractionDigits: 2, maximumFractionDigits: 2 })})` : "";
    },
    get ctQuedanHoy() {
      const u = this.ctUso; if (!u || !u.tope_dia) return null;
      return Math.max(0, u.tope_dia - u.hoy);
    },
    get ctTextoCosto() {
      const n = this.ctCosto, pagados = this.ct.marcados.length - n;
      let t = `${this.ct.marcados.length} de ${this.ctMax} marcados · ${n === 1 ? "cuesta 1 crédito" : `cuesta ${n} créditos`}${this.plata(n)}`;
      if (pagados > 0) t += ` · ${pagados} ya ${pagados === 1 ? "estaba pagado" : "estaban pagados"}`;
      return t;
    },
    async confirmarCt() {
      const a = this.ct.abierto, n = this.ctCosto, u = this.ctUso;
      if (!a || !this.ct.marcados.length || this.ct.confirmando) return;
      clearTimeout(this._tSel);
      let msg = `Se revelarán los correos de ${this.ct.marcados.length} ${this.ct.marcados.length === 1 ? "persona" : "personas"} de «${a.razon_social}».\n\n`
        + `Esto gasta ${n} ${n === 1 ? "crédito" : "créditos"} de Apollo${this.plata(n)}.`;
      if (u) msg += `\nHoy el equipo lleva ${u.hoy}${u.tope_dia ? ` de ${u.tope_dia}` : ""} créditos.`;
      msg += "\n\nDespués de confirmar no se puede cambiar la selección de esta empresa. ¿Seguir?";
      if (!confirm(msg)) return;
      this.ct.confirmando = true;
      try {
        const r = await api(`/api/contactos/${a.id}/confirmar`, { metodo: "POST", datos: { ids: this.ct.marcados } });
        this.verContactosDe(r);
        this.avisar(`Confirmada: ${r.n_contactos} contactos, ${r.gastados} ${r.gastados === 1 ? "crédito gastado" : "créditos gastados"}.`);
        this.cargarConsumo();
      } catch (e) { this.avisar(e.message, true); if (e.estado === 429 || e.estado >= 500) this.abrirContactos(a.id); }
      finally { this.ct.confirmando = false; this.cargarContactos(); }
    },
    async buscarDeNuevoCt() {
      const a = this.ct.abierto; if (!a) return;
      if (!confirm("Se vuelve a consultar Apollo para esta empresa (no gasta créditos de correo). Se pierde la selección actual. ¿Seguir?")) return;
      // con los países con que se buscó la primera vez
      const pais = this.ct.pais, paisC = this.ct.paisContactos;
      this.ct.pais = "pais" in a.empresa ? a.empresa.pais : pais;
      this.ct.paisContactos = "pais_contactos" in a.empresa ? a.empresa.pais_contactos : "";
      try { await this.buscarEmpresaCt({ ...a.empresa }, { forzar: true, org: a.empresa.org_elegida || null }); }
      finally { this.ct.pais = pais; this.ct.paisContactos = paisC; }
    },
    async borrarCt(r) {
      const txt = r.estado === "confirmada" ? "Se quita del archivo final con sus contactos (los créditos ya gastados no se recuperan)." : "Se quita de la lista; puedes volver a buscarla después.";
      if (!confirm(`¿Quitar «${r.razon_social}»? ${txt}`)) return;
      try { await api(`/api/contactos/${r.id}`, { metodo: "DELETE" }); this.avisar("Empresa quitada."); this.ct.abierto = null;
        if (this.ct.loteAbierto) this.abrirLote(this.ct.loteAbierto.lote.id); else this.cargarContactos(); }
      catch (e) { this.avisar(e.message, true); }
    },
    async editarContactoCt(i) {
      const a = this.ct.abierto, f = a.contactos[i];
      try { await api(`/api/contactos/${a.id}/contacto/${i}`, { metodo: "PUT", datos: { area: f.area, role: f.role } }); this.avisar("Guardado."); }
      catch (e) { this.avisar(e.message, true); }
    },
    get ctConfirmadas() { return this.ctEmpresas.filter(e => e.estado === "confirmada"); },
    ctExport(id) { return (this.ct.exportSel || []).includes(id); },
    get ctTodasExport() { return this.ctConfirmadas.length > 0 && this.ctConfirmadas.every(e => this.ctExport(e.id)); },
    get ctAlgunaExport() { return this.ctConfirmadas.some(e => this.ctExport(e.id)); },
    ctMarcarTodasExport(marcar) {
      const ids = this.ctConfirmadas.map(e => e.id);
      if (marcar === undefined) marcar = !this.ctTodasExport;
      this.ct.exportSel = marcar ? [...new Set([...(this.ct.exportSel || []), ...ids])] : (this.ct.exportSel || []).filter(x => !ids.includes(x));
    },
    get ctTextoPais() { return this.ct.pais ? "solo entre las de " + this.ct.pais : "en cualquier país"; },
    urlOrgApollo(id) { return id ? `https://app.apollo.io/#/organizations/${encodeURIComponent(id)}` : null; },
    urlPersonaApollo(id) { return id ? `https://app.apollo.io/#/people/${encodeURIComponent(id)}` : null; },
    ctToggleExport(id) { this.ct.exportSel = this.ctExport(id) ? this.ct.exportSel.filter(x => x !== id) : [...(this.ct.exportSel || []), id]; },
    get ctResumenExport() {
      const n = this.ctFilasExport, e = this.ctConfirmadas.filter(x => this.ctExport(x.id)).length;
      return `${n} ${n === 1 ? "contacto" : "contactos"} de ${e} ${e === 1 ? "empresa confirmada" : "empresas confirmadas"}, con las columnas de la hoja «Contactos». La columna de Salesforce sale en blanco.`;
    },
    get ctFilasExport() { return this.ctConfirmadas.filter(e => this.ctExport(e.id)).reduce((n, e) => n + e.n_contactos, 0); },
    urlContactos(formato) {
      return "/api/contactos-exportar?" + new URLSearchParams({ formato, ids: (this.ct.exportSel || []).join(",") });
    },
    async copiarContactos() {
      this.ct.copiando = true;
      try {
        const r = await api(this.urlContactos("tsv"));
        await this.alPortapapeles(r.texto);
        this.avisar(`Copiados ${r.filas} contactos. Pégalos en la primera celda libre de la hoja «Contactos».`);
      } catch (e) { this.avisar(e.message, true); }
      finally { this.ct.copiando = false; }
    },
    async guardarAjustesApollo() {
      try {
        const a = this.ct.ajustes;
        await api("/api/contactos-ajustes", { metodo: "PUT", datos: { tope_dia: +a.tope_dia || 0, solo_admin: !!a.solo_admin, precio_credito: +a.precio_credito || 0 } });
        await this.cargarConsumo(); this.avisar("Ajustes de Apollo guardados para todo el equipo.");
      } catch (e) { this.avisar(e.message, true); }
    },
    // grupos terminados (historial de contactos)
    verVistaCt(v) {
      this.ct.vista = v; this.ct.abierto = null; this.ct.loteAbierto = null;
      if (v === "historial") this.cargarLotes(); else if (v !== "csv") this.cargarContactos();
      window.scrollTo({ top: 0 });
    },
    // archivo descargado de Apollo (.csv) → hoja Contactos
    async leerCsvApollo(ev) {
      const archivo = ev.target.files?.[0]; ev.target.value = "";
      if (!archivo) return;
      if (archivo.size > 8_000_000) { this.avisar("El archivo pesa más de 8 MB.", true); return; }
      this.csv.leyendo = true;
      try {
        const texto = await archivo.text();
        const r = await api("/api/contactos-csv/leer", { metodo: "POST", datos: { texto, nombre: archivo.name } });
        Object.assign(this.csv, { texto, nombre: archivo.name, empresas: r.empresas, filas: r.filas, columnas: r.columnas,
                                  sinEstado: r.sin_estado_correo, vista: null });
        await this.vistaCsvApollo();
      } catch (e) { this.avisar(e.message, true); }
      finally { this.csv.leyendo = false; }
    },
    cuerpoCsvApollo(formato) {
      const c = this.csv, empresas = {};
      for (const e of c.empresas) empresas[e.apollo] = { razon_social: (e.razon_social || "").trim(), ruc: (e.ruc || "").trim() };
      return { texto: c.texto, nombre: c.nombre, empresas, formato, encabezados: c.encabezados };
    },
    async vistaCsvApollo() {
      if (!this.csv.texto) return;
      this.csv.trabajando = true;
      try { this.csv.vista = await api("/api/contactos-csv/convertir", { metodo: "POST", datos: this.cuerpoCsvApollo("json") }); }
      catch (e) { this.avisar(e.message, true); }
      finally { this.csv.trabajando = false; }
    },
    async copiarCsvApollo() {
      this.csv.trabajando = true;
      try {
        const r = await api("/api/contactos-csv/convertir", { metodo: "POST", datos: this.cuerpoCsvApollo("tsv") });
        await this.alPortapapeles(r.texto);
        this.avisar(`Copiados ${r.filas} contactos. Pégalos en la primera celda libre de la hoja «Contactos».`);
      } catch (e) { this.avisar(e.message || "No pude copiar. Usa «Descargar Excel».", true); }
      finally { this.csv.trabajando = false; }
    },
    async descargarCsvApollo() {
      this.csv.trabajando = true;
      try {
        const r = await fetch("/api/contactos-csv/convertir", { method: "POST", credentials: "same-origin",
          headers: { "X-Requested-With": "investigador", "Content-Type": "application/json" },
          body: JSON.stringify(this.cuerpoCsvApollo("xlsx")) });
        if (!r.ok) { const c = await r.json().catch(() => ({})); throw new Error(typeof c.detail === "string" ? c.detail : "No pude generar el Excel."); }
        const nombre = /filename="([^"]+)"/.exec(r.headers.get("content-disposition") || "")?.[1] || "contactos.xlsx";
        const url = URL.createObjectURL(await r.blob());
        const a = Object.assign(document.createElement("a"), { href: url, download: nombre });
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 2000);
      } catch (e) { this.avisar(e.message, true); }
      finally { this.csv.trabajando = false; }
    },
    async cargarLotes() {
      if (!this.ct.datos) this.cargarContactos();
      try { this.ct.lotes = (await api("/api/contactos-lotes")).lotes; } catch (e) { this.avisar(e.message, true); }
    },
    async abrirLote(id) {
      try { this.ct.loteAbierto = await api(`/api/contactos-lotes/${encodeURIComponent(id)}`); window.scrollTo({ top: 0 }); }
      catch (e) { this.ct.loteAbierto = null; this.cargarLotes(); if (e.estado !== 404) this.avisar(e.message, true); }
    },
    cerrarLote() { this.ct.loteAbierto = null; this.cargarLotes(); },
    get ctNombreLoteDefecto() {
      const paises = this.ctEmpresas.map(e => e.empresa?.pais).filter(Boolean);
      const pais = paises.sort((a, b) => paises.filter(x => x === b).length - paises.filter(x => x === a).length)[0] || this.ct.pais;
      const hoy = new Date().toLocaleDateString("es-CO", { day: "2-digit", month: "2-digit", year: "numeric" });
      return pais ? `${pais} · ${hoy}` : `Grupo del ${hoy}`;
    },
    abrirTerminar() {
      const e = this.ctEmpresas, conf = e.filter(x => x.estado === "confirmada");
      this.ct.dlgLote = { nombre: "", enviando: false, empresas: e.length, porRevisar: e.length - conf.length,
                          contactos: conf.reduce((n, x) => n + x.n_contactos, 0), creditos: e.reduce((n, x) => n + (x.creditos || 0), 0) };
      this.$nextTick(() => document.getElementById("campo-nombre-lote")?.focus());
    },
    async terminarGrupo() {
      const d = this.ct.dlgLote; if (!d || d.enviando) return;
      d.enviando = true;
      try {
        if (d.empresas) {
          const r = await api("/api/contactos/archivar", { metodo: "POST", datos: { nombre: d.nombre.trim() } });
          this.avisar(`Grupo «${r.nombre}» guardado en el historial. Contactos quedó listo para el siguiente.`);
        }
        this.ct.texto = ""; this.ct.pendientes = []; this.ct.sinLinkedin = []; this.ct.exportSel = null; this._ctVistas = null;
        this.ct.dlgLote = null;
        await this.cargarContactos();
      } catch (e) { d.enviando = false; this.avisar(e.message, true); }
    },
    async restaurarLote(l) {
      if (!confirm(`¿Devolver las ${l.n_empresas} empresas de «${l.nombre}» a Contactos? Se suman a las que haya ahí ahora.`)) return;
      try {
        const r = await api(`/api/contactos-lotes/${l.id}/restaurar`, { metodo: "POST" });
        let msg = `${r.devueltas} ${r.devueltas === 1 ? "empresa devuelta" : "empresas devueltas"} a Contactos.`;
        if (r.quedaron.length) msg += ` Se quedaron en el historial porque ya están en Contactos: ${r.quedaron.join(", ")}.`;
        this.avisar(msg, !r.devueltas);
        this.verVistaCt("actual");
      } catch (e) { this.avisar(e.message, true); }
    },
    async restaurarEmpresaCt() {
      const a = this.ct.abierto; if (!a) return;
      try {
        const r = await api(`/api/contactos/${a.id}/restaurar`, { metodo: "POST" });
        this.avisar(`«${r.razon_social}» volvió a Contactos.`);
        this.ct.vista = "actual"; this.ct.loteAbierto = null;
        this.verContactosDe(r); this.cargarContactos();
      } catch (e) { this.avisar(e.message, true); }
    },
    urlLote(formato) {
      return "/api/contactos-exportar?" + new URLSearchParams({ formato, lote: this.ct.loteAbierto?.lote.id || "" });
    },
    async copiarLote() {
      this.ct.copiando = true;
      try {
        const r = await api(this.urlLote("tsv"));
        await this.alPortapapeles(r.texto);
        this.avisar(`Copiados ${r.filas} contactos. Pégalos en la primera celda libre de la hoja «Contactos».`);
      } catch (e) { this.avisar(e.message, true); }
      finally { this.ct.copiando = false; }
    },
    get maxPersonaApollo() { return Math.max(1, ...(this.consumo?.apollo?.por_usuario || []).map(p => p.creditos)); },
  }));
});
