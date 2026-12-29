#!/usr/bin/env python3
"""KUBEL — Lector de ONRED (v5, 12/11/2026). Vive en el servidor kubel-onred (Clouding.io, Barcelona).

ONRED solo admite conexiones desde España, así que este programa entra en el portal, descarga las listas
y las fichas de los servicios y se las manda a KUBEL (Edge Function onred-recibir), que es quien las lee y
las guarda. SOLO LECTURA: nunca graba nada en el portal. Lo único que «pulsa» es el botón Valoración de la ficha de
gestión (abre la ventana con los importes, igual que el navegador; no cambia nada) para que KUBEL ponga el importe en Facturación.

Configuración en /etc/kubel-onred.env (solo root; la lee este programa): ONRED_USUARIO, ONRED_CLAVE, KUBEL_SECRETO [, KUBEL_URL].
Uso:  lector.py            una pasada completa (lo lanza el temporizador kubel-onred.timer)
      lector.py --prueba   solo entra y cuenta los servicios de cada lista (no manda nada a KUBEL)
Sin paquetes extra: solo Python 3.
"""
import html as htmlmod
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = 'lector-15'  # v15: resultado_cita reconoce la confirmación EXPLÍCITA de ONRED («Cambio de Cita realizado» / «Cita realizada») y NO la marca error aunque la página traiga un aviso tipo «Por horario no se puede picar a esta hora (Rango max.permitido 1 hora)» (es aviso, no rechazo —como el 1213 de SIGMA—). v14: el desplegable de acción es «DDLEstablecerCitaAcción» CON TILDE → búsqueda tolerante (v12/v13 buscaban «Accion» sin tilde y no lo hallaban: v12 pulsaba Aceptar sin elegir acción y rebotaba al menú). Ahora selecciona acción=1 y Aceptar para abrir el form de fecha. v13: «Establecer Cita» — el paso de acción (DDL) SOLO se hace si el formulario de fecha aún no está (v12 pulsaba Aceptar sobre el form vacío y ONRED rebotaba al menú); si falta el form, el error vuelca el inventario de controles reales del diálogo para afinar. v12: el postback de selección va en el ONCLICK del <tr> y ONRED escapa las comillas como &#39; → se DESESCAPA la fila antes de casar `__doPostBack('…','Select$N')` (v10/v11 buscaban comillas literales y no lo encontraban). v11: diagnóstico con HTML REAL (ventana del crudo alrededor del nº + patrones __doPostBack de la página) cuando localiza la fila pero no el «Select$»; para ver el control real de selección sin adivinar. v10: la fila de la cita se casa por el TEXTO de la celda del nº (como el scraper), no por regex sobre el HTML crudo (toleraba mal &nbsp;/<a>). v9: ESCRIBE citas en el portal (SQL 62). KUBEL manda en la ronda 1 `citar` (citas en cola); el lector, con la sesión ya válida y ANTES de las valoraciones (que inutilizan la sesión), ejecuta cada una —«Establecer Cita» (servicio Pendiente de cita, 5 postbacks, franja horaria entera 8–20, sin motivo) o «Cambiar Cita» (servicio citado, DDHorasDesde con autopostback que rellena Hasta, motivo 1–7, comentario)— localizando cada control por el final de su name/id (tolerante al prefijo ASP.NET) y la fila por el nº de servicio en la tabla; si no encuentra un control, aborta ESA cita sin enviar nada (error) y sigue con las demás. El resultado de cada cita vuelve a KUBEL (ronda 2, resultados_citas). La detección de «hecho/error» tras el último Aceptar es heurística y puede afinarse con el HTML real de la primera pasada. v8: antes de la ficha pasa por la lista tras entrar y, si ONRED pide el login, apunta la url y las cookies (nombres) en el error; la ficha se manda con «Ver Personas Relacionadas» abierto (teléfonos del asegurado, perjudicados y administrador; solo lectura, si falla se manda la ficha normal). v7: entrar = sesión NUEVA (borra las cookies: tras abrir una Valoración, ONRED deja la sesión del servidor inservible para las fichas y volver a entrar con la misma no basta); tras las valoraciones no se guarda la sesión. v6: si ONRED cierra la sesión en una Valoración, entra de nuevo (hasta 3 veces) y sigue con las demás. v5: lee la «Valoración» de los servicios que pide KUBEL (importe para Facturación). v4: renueva la sesión como mucho una vez por pasada. v3: se actualiza solo cuando KUBEL lo pide (lector_commit). v2: si una ficha pide entrar (sesión de ONRED a medias), entra de nuevo y la repite
BASE = os.environ.get('ONRED_BASE', 'https://www.funcionareparaciones.es/cronosp/')  # ONRED_BASE: solo pruebas
KUBEL_URL_DEF = 'https://hytmotuhdxbzpustnlzx.supabase.co/functions/v1/onred-recibir'
COOKIES = os.environ.get('ONRED_COOKIES', '/var/lib/kubel-onred/cookies.txt')
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/157.0.0.0 Safari/537.36')
LISTAS = [('cita', 'pendiente_cita'), ('atencion', 'citado'), ('encurso', 'en_curso')]
TANDA = 8          # fichas por envío a KUBEL
TOPE = 8 * 60      # segundos máximos por pasada
PAUSA = float(os.environ.get("ONRED_PAUSA", "1.0"))        # segundos entre páginas (no cargar el portal)


ENVF = '/etc/kubel-onred.env'


def config():
    """Lee /etc/kubel-onred.env tal cual (CLAVE=valor por línea; la contraseña puede llevar cualquier signo)."""
    c = {}
    try:
        with open(ENVF, encoding='utf-8') as f:
            for linea in f:
                linea = linea.rstrip('\r\n')
                if '=' in linea and not linea.startswith('#'):
                    k, v = linea.split('=', 1)
                    c[k.strip()] = v
    except FileNotFoundError:
        pass
    for k in ('ONRED_USUARIO', 'ONRED_CLAVE', 'KUBEL_SECRETO', 'KUBEL_URL'):
        if os.environ.get(k):
            c[k] = os.environ[k]
    return c


CFG = {}


COMMIT_F = '/opt/kubel-onred/commit'
REPO_RAW = 'https://raw.githubusercontent.com/kubelapp/kubelapp.github.io/'


def actualizar(commit):
    """Descarga lector.py del repo de KUBEL en el commit indicado y sustituye a este (vale desde la próxima pasada)."""
    if not commit or not re.fullmatch(r'[0-9a-f]{40}', commit):
        return
    try:
        with open(COMMIT_F) as f:
            if f.read().strip() == commit:
                return
    except FileNotFoundError:
        pass
    destino = os.path.abspath(__file__)
    try:
        with urllib.request.urlopen(REPO_RAW + commit + '/onred-lector/lector.py', timeout=60) as r:
            codigo = r.read()
        compile(codigo, 'lector.py', 'exec')  # que sea Python válido antes de cambiar nada
        with open(destino + '.nuevo', 'wb') as f:
            f.write(codigo)
        os.chmod(destino + '.nuevo', 0o755)
        os.replace(destino + '.nuevo', destino)
        with open(COMMIT_F, 'w') as f:
            f.write(commit)
        print('Lector actualizado a', commit[:7], '(se usará en la próxima pasada)')
    except Exception as e:  # noqa: BLE001 — si falla, sigue la versión actual
        print('No se pudo actualizar el lector:', e)


class Fallo(Exception):
    pass


class Portal:
    def __init__(self):
        os.makedirs(os.path.dirname(COOKIES), mode=0o700, exist_ok=True)
        self.jar = http.cookiejar.LWPCookieJar(COOKIES)
        try:
            self.jar.load(ignore_discard=True, ignore_expires=True)
        except (FileNotFoundError, http.cookiejar.LoadError):
            pass
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.ultima = BASE + 'Login.aspx'
        self.diag = ''

    def guardar(self):
        self.jar.save(ignore_discard=True, ignore_expires=True)
        os.chmod(COOKIES, 0o600)

    def pedir(self, ruta, form=None):
        url = ruta if ruta.startswith('http') else BASE + ruta
        datos = urllib.parse.urlencode(form).encode() if form is not None else None
        req = urllib.request.Request(url, data=datos, headers={
            'User-Agent': UA, 'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'es-ES,es;q=0.9', 'Referer': self.ultima})
        if datos:
            req.add_header('Content-Type', 'application/x-www-form-urlencoded')
            req.add_header('Origin', 'https://www.funcionareparaciones.es')
        try:
            with self.op.open(req, timeout=30) as r:
                html = r.read().decode(r.headers.get_content_charset() or 'utf-8', 'replace')
                final = r.geturl()
        except urllib.error.HTTPError as e:
            if 'Mantenimiento' in (e.geturl() or ''):
                raise Fallo('El portal dio error (página de mantenimiento) en ' + ruta.split('?')[0])
            raise Fallo(f'El portal respondió {e.code} en ' + ruta.split('?')[0])
        if re.search(r'Mantenimiento\.htm', final, re.I):
            raise Fallo('El portal dio error (página de mantenimiento) en ' + ruta.split('?')[0])
        self.ultima = final
        time.sleep(PAUSA)
        return html


def pide_login(html):
    return 'Login1$UserName' in html


def campos(html):
    """Todos los <input> del formulario salvo botones y casillas (como el navegador)."""
    f = {}
    for m in re.finditer(r'<input\b[^>]*>', html, re.I):
        t = m.group(0)
        nombre = re.search(r'\bname="([^"]*)"', t)
        if not nombre:
            continue
        tipo = (re.search(r'\btype="([^"]*)"', t) or [None, 'text'])[1].lower()
        if tipo in ('submit', 'image', 'button', 'checkbox', 'radio'):
            continue
        valor = re.search(r'\bvalue="([^"]*)"', t)
        f[nombre.group(1)] = (valor.group(1) if valor else '').replace('&amp;', '&').replace('&quot;', '"') \
            .replace('&lt;', '<').replace('&gt;', '>').replace('&#39;', "'")
    return f


def entrar(p, usuario, clave):
    p.jar.clear()  # sesión nueva en el servidor de ONRED (la vieja puede haber quedado inservible)
    html = p.pedir('Login.aspx')
    f = campos(html)
    f['__EVENTTARGET'] = ''
    f['__EVENTARGUMENT'] = ''
    f['ctl00$ContentPlaceHolder1$Login1$UserName'] = usuario
    f['ctl00$ContentPlaceHolder1$Login1$Password'] = clave
    f['ctl00$ContentPlaceHolder1$Login1$LoginButton'] = 'Inicia sesión'
    html = p.pedir('Login.aspx', f)
    t = re.sub(r'<[^>]+>', ' ', ligero(html))
    p.diag = p.ultima.split('#')[0][-70:] + ' «' + re.sub(r'\s+', ' ', htmlmod.unescape(t)).strip()[:350] + '»'
    m = re.search(r'Profesional:\s*(\d+)', html)
    if m:
        return m.group(1)
    if pide_login(html):
        aviso = 'captcha' if re.search(r'CaptchaCode|LBD_CaptchaDiv', html, re.I) else 'usuario o clave, o bloqueo'
        raise Fallo('No se pudo entrar en ONRED (' + aviso + ')')
    m = re.search(r'Profesional:\s*(\d+)', p.pedir('Iniciador.aspx'))
    if not m:
        raise Fallo('No se pudo entrar en ONRED (sin página de inicio)')
    return m.group(1)


def formulario(html):
    """Lo que manda el navegador al pulsar un botón: inputs (sin botones ni casillas desmarcadas) y desplegables."""
    f = campos(html)
    for m in re.finditer(r'<input\b[^>]*>', html, re.I):
        t = m.group(0)
        if re.search(r'\btype="(checkbox|radio)"', t, re.I) and re.search(r'\bchecked\b', t, re.I):
            n = re.search(r'\bname="([^"]*)"', t)
            v = re.search(r'\bvalue="([^"]*)"', t)
            if n:
                f[htmlmod.unescape(n.group(1))] = htmlmod.unescape(v.group(1)) if v else 'on'
    for m in re.finditer(r'<select\b([^>]*)>([\s\S]*?)</select>', html, re.I):
        n = re.search(r'\bname="([^"]*)"', m.group(1))
        if not n:
            continue
        op = re.search(r'<option\b[^>]*\bselected\b[^>]*>', m.group(2), re.I) or re.search(r'<option\b[^>]*>', m.group(2), re.I)
        v = re.search(r'\bvalue="([^"]*)"', op.group(0)) if op else None
        f[htmlmod.unescape(n.group(1))] = htmlmod.unescape(v.group(1)) if v else ''
    return f


def valoracion(p, n, prof):
    """Abre la ventana «Valoración» de la ficha de gestión (id=3_…) y devuelve la página. Solo lectura."""
    ruta = f'Pantallas/Servicios/VerServicio.aspx?id=3_{n}_{prof}'
    html = p.pedir(ruta)
    if pide_login(html):
        return html
    b = None
    for m in re.finditer(r'<input\b[^>]*>', html, re.I):
        if re.search(r'\bid="[^"]*BtnOpcValoracionServ"', m.group(0)):
            b = m.group(0)
            break
    if not b:
        t = re.sub(r'<[^>]+>', ' ', ligero(html))
        t = re.sub(r'\s+', ' ', htmlmod.unescape(t)).strip()
        raise Fallo('La ficha no tiene el botón Valoración: ' + t[:150])
    f = formulario(html)
    f['__EVENTTARGET'] = ''
    f['__EVENTARGUMENT'] = ''
    f[htmlmod.unescape(re.search(r'\bname="([^"]*)"', b).group(1))] = htmlmod.unescape(
        (re.search(r'\bvalue="([^"]*)"', b) or [None, 'Valoración'])[1])
    return p.pedir(ruta, f)


def con_personas(p, ruta, html):
    """Pulsa «Ver Personas Relacionadas» (solo muestra la tabla con los teléfonos; no graba nada). Si algo falla, la ficha normal."""
    b = None
    for m in re.finditer(r'<input\b[^>]*>', html, re.I):
        if re.search(r'\bid="ContentPlaceHolder1_DatosCli_BtnVerPersR"', m.group(0)):
            b = m.group(0)
            break
    if not b:
        return html
    try:
        f = formulario(html)
        f['__EVENTTARGET'] = ''
        f['__EVENTARGUMENT'] = ''
        f[htmlmod.unescape(re.search(r'\bname="([^"]*)"', b).group(1))] = htmlmod.unescape(
            (re.search(r'\bvalue="([^"]*)"', b) or [None, 'Ver Personas Relacionadas'])[1])
        h2 = p.pedir(ruta, f)
    except Exception as e:  # noqa: BLE001
        print('Personas relacionadas no disponibles:', e)
        return html
    if pide_login(h2) or 'DatosCli_TxtNumservicio' not in h2:
        return html
    return h2


# ---------------------------------------------------------------------------
# Escribir citas en el portal (SQL 62). SOLO se ejecuta lo que KUBEL manda en `citar`.
# Cada paso localiza su control por el FINAL del name/id (los prefijos ASP.NET cambian) y, si no está,
# aborta esa cita sin enviar nada. Nunca se inventa un control ni se fuerza un envío.
# ---------------------------------------------------------------------------
def control(html, suf):
    """Nombre completo (atributo name) del <input>/<select>/<button> cuyo name o id termina en `suf`. None si no está."""
    suf = suf.lower()
    for m in re.finditer(r'<(?:input|select|button)\b[^>]*>', html, re.I):
        t = m.group(0)
        n = re.search(r'\bname="([^"]*)"', t)
        i = re.search(r'\bid="([^"]*)"', t)
        name = htmlmod.unescape(n.group(1)) if n else None
        idv = htmlmod.unescape(i.group(1)) if i else None
        if (name and name.lower().endswith(suf)) or (idv and idv.lower().endswith(suf)):
            return name or idv
    return None


def opciones(html, name):
    """Valores de las <option> del <select> con ese name, en orden."""
    m = re.search(r'<select\b[^>]*\bname="' + re.escape(name) + r'"[^>]*>([\s\S]*?)</select>', html, re.I)
    if not m:
        return []
    return [htmlmod.unescape(v) for v in re.findall(r'<option\b[^>]*\bvalue="([^"]*)"', m.group(1), re.I)]


def valor_hora(html, name, entero, dos_puntos=False):
    """El valor de <option> de ese <select> para la hora entera dada. «Establecer» usa 8/08; «Cambiar» usa 08:00."""
    ops = opciones(html, name)
    cand = ([f'{entero:02d}:00', f'{entero}:00'] if dos_puntos else [str(entero), f'{entero:02d}'])
    for c in cand:
        if c in ops:
            return c
    for o in ops:  # por el número de hora que empiece la opción
        mm = re.match(r'^\s*(\d{1,2})', o)
        if mm and int(mm.group(1)) == entero:
            return o
    return cand[0]


def _celda_txt(td):
    """Texto visible de una celda: quita etiquetas, decodifica entidades y &nbsp;, colapsa espacios. Como el scraper (leerLista)."""
    return re.sub(r'\s+', ' ', htmlmod.unescape(re.sub(r'<[^>]+>', ' ', td)).replace('\xa0', ' ')).strip()


def _muestra_html(html, numero):
    """Diagnóstico con el HTML REAL: ventana del crudo alrededor de la celda del nº (ve el marcado aunque haya tablas
    anidadas) + patrones __doPostBack('target','arg') distintos de la página. Para afinar el control sin adivinar."""
    num = str(numero).strip()
    pos = -1
    for mtd in re.finditer(r'<td\b[^>]*>([\s\S]*?)</td>', html, re.I):
        if _celda_txt(mtd.group(1)) == num:
            pos = mtd.start()
            break
    if pos < 0:
        m = re.search(r'(?<!\d)' + re.escape(num) + r'(?!\d)', html)
        pos = m.start() if m else -1
    ventana = re.sub(r'\s+', ' ', html[max(0, pos - 500):pos + 900]).strip() if pos >= 0 else '(nº no hallado en el crudo)'
    dpb = []
    for mm in re.finditer(r"__doPostBack\('([^']*)','([^']*)'\)", html):
        par = f'{mm.group(1)}|{mm.group(2)}'
        if par not in dpb:
            dpb.append(par)
        if len(dpb) >= 4:
            break
    return f'VENTANA≪{ventana[:900]}≫ DOPOSTBACK≪{" ;; ".join(dpb)[:300]}≫'


def fila_postback(html, numero, lista_txt):
    """(target, argument) del «Select» de la fila cuyo nº de servicio es `numero`.
    Casa el nº como TEXTO de una celda (tolerante a <a>/<span>/&nbsp;, igual que el scraper), no por regex sobre el HTML crudo.
    Aborta con un Fallo descriptivo —que incluye HTML real— si no encuentra la fila o el enlace Select. Nunca adivina el control."""
    num = str(numero).strip()
    fila = None
    for tr in re.findall(r'<tr\b[\s\S]*?</tr>', html, re.I):
        celdas = [_celda_txt(c) for c in re.findall(r'<td\b[^>]*>([\s\S]*?)</td>', tr, re.I)]
        if num in celdas:
            fila = tr
            break
    if fila is None:
        en_pagina = bool(re.search(r'(?<!\d)' + re.escape(num) + r'(?!\d)', _celda_txt(html)))
        nsel = len(re.findall(r"'Select\$\d+'", html))
        raise Fallo(f'El servicio {num} no aparece en «{lista_txt}» como fila (en el texto: {"sí" if en_pagina else "no"}; '
                    f'«Select$» en la página: {nsel}). {_muestra_html(html, num)}')
    # El postback de selección va en el ONCLICK del propio <tr> y ONRED escapa las comillas como &#39;
    # (p.ej. onclick="javascript:__doPostBack(&#39;…$GVServPtes1erCtoProf&#39;,&#39;Select$5&#39;)") → desescapar antes de casar.
    m = re.search(r"__doPostBack\('([^']+)','(Select\$\d+)'\)", htmlmod.unescape(fila))
    if not m:
        raise Fallo(f'Fila de {num} localizada en «{lista_txt}», pero sin enlace «Select$». {_muestra_html(html, num)}')
    return htmlmod.unescape(m.group(1)), htmlmod.unescape(m.group(2))


def postback(p, pagina, html, target='', argument='', extra=None, boton=None):
    """Un postback ASP.NET: formulario(html) + __EVENTTARGET/ARGUMENT (o un botón) + campos extra. Devuelve el html."""
    f = formulario(html)
    f['__EVENTTARGET'] = target
    f['__EVENTARGUMENT'] = argument
    if boton:
        f[boton[0]] = boton[1]
    if extra:
        f.update(extra)
    return p.pedir(pagina, f)


def _texto(html):
    return re.sub(r'\s+', ' ', htmlmod.unescape(re.sub(r'<[^>]+>', ' ', ligero(html)))).strip()


def _diag(msg, html):
    return msg + ': «' + _texto(html)[:200] + '»'


def _controles(html):
    """Sufijos de name/id de los controles de formulario presentes (diagnóstico del diálogo real)."""
    vis = []
    for m in re.finditer(r'<(?:input|select|button|textarea)\b[^>]*>', html, re.I):
        t = m.group(0)
        n = re.search(r'\b(?:name|id)="([^"]*)"', t)
        if not n:
            continue
        ty = re.search(r'\btype="([^"]*)"', t)
        x = htmlmod.unescape(n.group(1)).split('$')[-1] + (f'[{ty.group(1)}]' if ty else '')
        if x not in vis:
            vis.append(x)
    return ', '.join(vis)[:420]


def resultado_cita(html):
    """Interpreta la página tras el último «Aceptar». Devuelve el mensaje si fue bien; lanza Fallo si no."""
    if pide_login(html):
        raise Fallo('ONRED cerró la sesión al guardar la cita')
    t = _texto(html)
    # Confirmación EXPLÍCITA de ONRED: la cita se guardó, aunque la página traiga avisos
    # («Por horario no se puede picar a esta hora (Rango max.permitido 1 hora)» es un AVISO, no un rechazo).
    exito = re.search(r'(cambio de cita realizad|cita\s+realizad|establecer cita realizad|cita\s+(establecid|guardad|grabad))', t, re.I)
    if exito:
        return ('Cita puesta en ONRED. ' + t[max(0, exito.start() - 15):exito.start() + 120]).strip(), None
    m = re.search(r'(no se puede|no es posible|obligatori|debe (introducir|seleccionar|elegir)'
                  r'|fecha[^.]{0,20}(inv|incorrect|anterior)|hora[^.]{0,20}(inv|incorrect)|error)', t, re.I)
    if m:
        return None, 'ONRED no aceptó la cita: ' + t[max(0, m.start() - 20):m.start() + 140]
    return ('Cita puesta en ONRED. ' + t[:160]).strip(), None


def establecer_cita(p, html, pagina, c):
    """«Establecer Cita» (servicio «Pendiente de cita»). 5 postbacks; horas = entero 8..20; sin motivo."""
    target, arg = fila_postback(html, c['numero'], 'Pendiente de cita')
    html = postback(p, pagina, html, target, arg)                       # 1) seleccionar la fila
    b = control(html, 'BtnEstablecerCita')
    if not b:
        raise Fallo(_diag('No aparece el botón «Establecer Cita»', html))
    html = postback(p, pagina, html, boton=(b, 'Establecer Cita'))      # 2) abrir Establecer Cita
    b = control(html, 'BtnPreguntaSi')                                  # 3) «¿Se puede citar?» → Sí (si lo pregunta)
    if b:
        html = postback(p, pagina, html, boton=(b, 'Sí'))
    # 4) Paso de acción SOLO si el formulario de fecha aún no está presente: si ya está, pulsar «Aceptar» aquí
    #    lo enviaría vacío y ONRED rebota al menú (era el fallo de v12).
    if not control(html, 'TxtEstablecerCita1Fecha'):
        # El desplegable real es «DDLEstablecerCitaAcción» (CON TILDE) → búsqueda tolerante a la tilde/forma Unicode.
        ddl = control(html, 'DDLEstablecerCitaAcción') or control(html, 'DDLEstablecerCitaAccion')
        if not ddl:
            mddl = re.search(r'name="([^"]*DDLEstablecerCitaAcc[^"]*)"', html, re.I)
            ddl = htmlmod.unescape(mddl.group(1)) if mddl else None
        acep = control(html, 'BtnEstablecerCitaAceptar')
        if ddl and acep:                                                # elegir «Introducir fecha y hora» (=1) + Aceptar
            html = postback(p, pagina, html, extra={ddl: '1'}, boton=(acep, 'Aceptar'))
    fecha = control(html, 'TxtEstablecerCita1Fecha')                    # 5) formulario fecha + franja + comentario + Aceptar
    desde = control(html, 'DDLHoraDesde1')
    hasta = control(html, 'DDLHoraHasta1')
    com = control(html, 'TxtEstablecerCita1Comentario')
    acep = control(html, 'BtnEstablecerCitaAceptar')
    if not (fecha and desde and acep):
        raise Fallo(f'No aparece el formulario de fecha/hora de «Establecer Cita». Controles del diálogo: [{_controles(html)}] · Texto: «{_texto(html)[:140]}»')
    extra = {fecha: c['fecha'], desde: valor_hora(html, desde, c['desde'])}   # 5) fecha + franja + comentario + Aceptar
    if hasta:
        extra[hasta] = valor_hora(html, hasta, c['hasta'])
    if com:
        extra[com] = c.get('comentario') or ''
    html = postback(p, pagina, html, extra=extra, boton=(acep, 'Aceptar'))
    ok, err = resultado_cita(html)
    if err:
        raise Fallo(err)
    return ok


def cambiar_cita(p, html, pagina, c):
    """«Cambiar Cita» (servicio citado). DDHorasDesde con autopostback rellena Hasta; motivo 1..7 + comentario."""
    target, arg = fila_postback(html, c['numero'], 'Citado pendiente de atención')
    html = postback(p, pagina, html, target, arg)                       # 1) seleccionar la fila
    b = control(html, 'BtnCambioCita')
    if not b:
        raise Fallo(_diag('No aparece el botón «Cambiar Cita»', html))
    html = postback(p, pagina, html, boton=(b, 'Cambiar Cita'))         # 2) abrir Cambiar Cita
    fecha = control(html, 'TxtFecCita')
    desde = control(html, 'DDHorasDesde')
    if not (fecha and desde):
        raise Fallo(_diag('No aparece el formulario de «Cambiar Cita»', html))
    vdesde = valor_hora(html, desde, c['desde'], dos_puntos=True)
    # 3) fecha + hora desde → autopostback que rellena «Hasta»
    html = postback(p, pagina, html, target=desde, extra={fecha: c['fecha'], desde: vdesde})
    hasta = control(html, 'DDHorasHasta')
    motivo = control(html, 'DDlismtocambiocita')
    com = control(html, 'TxtComentCita')
    acep = control(html, 'BtnExeCambioCita')
    if not acep:
        raise Fallo(_diag('No aparece el «Aceptar» de «Cambiar Cita»', html))
    extra = {desde: vdesde}
    if fecha:
        extra[control(html, 'TxtFecCita') or fecha] = c['fecha']
    if hasta:
        extra[hasta] = valor_hora(html, hasta, c['hasta'], dos_puntos=True)
    if motivo and c.get('motivo'):
        extra[motivo] = str(c['motivo'])
    if com:
        extra[com] = (c.get('comentario') or '')[:100]
    html = postback(p, pagina, html, extra=extra, boton=(acep, 'Aceptar'))   # 4) motivo + comentario + Aceptar
    ok, err = resultado_cita(html)
    if err:
        raise Fallo(err)
    return ok


def ligero(html):
    """Quita lo que KUBEL no necesita (estado ASP.NET y scripts) para mandar menos datos."""
    html = re.sub(r'<input[^>]*name="__(VIEWSTATE|EVENTVALIDATION)[^"]*"[^>]*>', '', html, flags=re.I)
    return re.sub(r'<script\b[\s\S]*?</script>', '', html, flags=re.I)


def a_kubel(cuerpo):
    datos = json.dumps(cuerpo).encode()
    req = urllib.request.Request(CFG.get('KUBEL_URL') or KUBEL_URL_DEF, data=datos, headers={
        'Content-Type': 'application/json', 'x-onred-lector': CFG['KUBEL_SECRETO']})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise Fallo(f'KUBEL respondió {e.code}' + (' (secreto del lector no reconocido)' if e.code == 401 else ''))


def main():
    prueba = '--prueba' in sys.argv
    CFG.update(config())
    usuario = CFG.get('ONRED_USUARIO', '').strip()
    clave = CFG.get('ONRED_CLAVE', '').strip()
    if not usuario or not clave or (not prueba and not CFG.get('KUBEL_SECRETO')):
        print('Falta ONRED_USUARIO / ONRED_CLAVE / KUBEL_SECRETO en /etc/kubel-onred.env')
        return 2
    inicio = time.time()
    seg = lambda: round(time.time() - inicio, 1)
    p = Portal()
    prof = None
    try:
        # Se reutiliza la sesión guardada; solo se entra con usuario y clave si ha caducado
        listas = {}
        for prog, nombre in LISTAS:
            html = p.pedir(f'Iniciador.aspx?prog={prog}')
            if pide_login(html):
                prof = entrar(p, usuario, clave)
                print('Entrada en ONRED, profesional', prof)
                html = p.pedir(f'Iniciador.aspx?prog={prog}')
                if pide_login(html):
                    raise Fallo('ONRED vuelve a pedir el login tras entrar')
            if not prof:
                m = re.search(r'Profesional:\s*(\d+)', html)
                prof = m.group(1) if m else None
            listas[nombre] = ligero(html)
        if not prof:  # la sesión guardada no dejó ver el nº de profesional: entrar de nuevo
            prof = entrar(p, usuario, clave)
        p.guardar()
        if prueba:
            for nombre, html in listas.items():
                nums = sorted(set(re.findall(r'>\s*(\d{7})\s*<', html)))
                print(f'{nombre}: {len(nums)} servicio(s) {" ".join(nums)}')
            print(f'HA ENTRADO (profesional {prof}) en {seg()} s. Prueba: no se ha mandado nada a KUBEL.')
            return 0

        r = a_kubel({'lector': VERSION, 'ronda': 1, 'profesional': prof, 'segundos': seg(), 'listas': listas})
        if not r.get('ok'):
            print('KUBEL no aceptó las listas:', r.get('error'))
            return 1
        pedir = r.get('pedir') or []
        actualizar(r.get('lector_commit'))
        print(f"Listas enviadas: {r.get('nuevos')} nuevo(s), {r.get('desaparecidos')} desaparecido(s); "
              f'{len(pedir)} ficha(s) pedidas')
        tanda, enviadas, renovada = {}, 0, False
        for n in pedir:
            if time.time() - inicio > TOPE:
                print('Tope de tiempo: quedan fichas para la próxima pasada')
                break
            try:
                html = p.pedir(f'Pantallas/Servicios/VerServicio.aspx?id=0_{n}_{prof}')
                if pide_login(html) and not renovada:
                    # La sesión guardada vale para las listas pero no para las fichas: entrar (una vez) y repetir
                    prof = entrar(p, usuario, clave)
                    renovada = True
                    print('Sesión de ONRED renovada para las fichas')
                    p.pedir('Iniciador.aspx?prog=cita')  # pasar por la lista, como el navegador, antes de la ficha
                    html = p.pedir(f'Pantallas/Servicios/VerServicio.aspx?id=0_{n}_{prof}')
                if pide_login(html):
                    # Diagnóstico (sin valores de cookies): adónde llevó ONRED y qué cookies hay
                    galletas = ','.join(sorted({f'{c.name}@{c.path}' for c in p.jar}))
                    raise Fallo(f'ONRED pide el login en la ficha · cookies={galletas[:120]} · tras entrar: {p.diag}')
                html = con_personas(p, f'Pantallas/Servicios/VerServicio.aspx?id=0_{n}_{prof}', html)
                tanda[n] = ligero(html)
            except Fallo as e:
                tanda[n] = {'error': str(e)}
            if len(tanda) >= TANDA:
                enviadas += a_kubel({'lector': VERSION, 'ronda': 2, 'lectura': r.get('lectura'),
                                     'segundos': seg(), 'fichas': tanda}).get('fichas', 0)
                tanda = {}
        if tanda:
            enviadas += a_kubel({'lector': VERSION, 'ronda': 2, 'lectura': r.get('lectura'),
                                 'segundos': seg(), 'fichas': tanda}).get('fichas', 0)
        # Citas que KUBEL quiere escribir en el portal (SQL 62). Con la sesión ya válida y ANTES de las
        # valoraciones (que la inutilizan). El resultado de cada una vuelve a KUBEL (ronda 2).
        citas = r.get('citar') or []
        if citas:
            res, hechas = {}, 0
            for c in citas:
                if time.time() - inicio > TOPE:
                    res[c['id']] = {'error': 'Sin tiempo en esta pasada; se reintenta en la siguiente'}
                    continue
                try:
                    prog = 'cita' if c['accion'] == 'establecer' else 'atencion'
                    html = p.pedir(f'Iniciador.aspx?prog={prog}')
                    if pide_login(html):
                        prof = entrar(p, usuario, clave)
                        html = p.pedir(f'Iniciador.aspx?prog={prog}')
                        if pide_login(html):
                            raise Fallo('ONRED pide el login antes de escribir la cita')
                    pagina = p.ultima
                    fn = establecer_cita if c['accion'] == 'establecer' else cambiar_cita
                    res[c['id']] = {'ok': True, 'mensaje': fn(p, html, pagina, c)}
                    hechas += 1
                except Fallo as e:
                    res[c['id']] = {'error': str(e)}
                except Exception as e:  # noqa: BLE001
                    res[c['id']] = {'error': f'{type(e).__name__}: {e}'}
            a_kubel({'lector': VERSION, 'ronda': 2, 'lectura': r.get('lectura'), 'segundos': seg(), 'resultados_citas': res})
            p.jar.clear()  # tras escribir, sesión nueva para lo que siga (igual que tras las valoraciones)
            print(f'Citas escritas en ONRED: {hechas}/{len(citas)}.')
        # Valoraciones (importe para Facturación), en tandas de 4 (páginas grandes)
        vals, nval, reentradas = {}, 0, 0
        for n in r.get('valorar') or []:
            if time.time() - inicio > TOPE:
                print('Tope de tiempo: quedan valoraciones para la próxima pasada')
                break
            try:
                html = valoracion(p, n, prof)
                if pide_login(html) and reentradas < 3:
                    # ONRED a veces cierra la sesión al pedir la ficha de gestión de un servicio: entrar y repetir
                    prof = entrar(p, usuario, clave)
                    reentradas += 1
                    print('Sesión de ONRED renovada para la Valoración de', n)
                    html = valoracion(p, n, prof)
                if pide_login(html):
                    raise Fallo('ONRED no deja ver la Valoración de este servicio')
                vals[n] = ligero(html)
            except Fallo as e:
                vals[n] = {'error': str(e)}
            if len(vals) >= 4:
                nval += a_kubel({'lector': VERSION, 'ronda': 2, 'lectura': r.get('lectura'), 'segundos': seg(),
                                 'valoraciones': vals}).get('valorados') or 0
                vals = {}
        if vals:
            nval += a_kubel({'lector': VERSION, 'ronda': 2, 'lectura': r.get('lectura'), 'segundos': seg(),
                             'valoraciones': vals}).get('valorados') or 0
        if r.get('valorar'):
            p.jar.clear()  # tras abrir valoraciones la sesión no vale para las fichas: la próxima pasada entra de nuevo
        p.guardar()
        print(f'Fichas guardadas en KUBEL: {enviadas}. Valoraciones con cambios: {nval}. Pasada terminada en {seg()} s.')
        return 0
    except Exception as e:  # noqa: BLE001 — cualquier fallo se apunta en KUBEL
        msg = str(e) if isinstance(e, Fallo) else f'{type(e).__name__}: {e}'
        print('ERROR:', msg)
        if not prueba and CFG.get('KUBEL_SECRETO'):
            try:
                a_kubel({'lector': VERSION, 'profesional': prof, 'segundos': seg(), 'error': msg})
            except Exception as e2:  # noqa: BLE001
                print('Tampoco se pudo avisar a KUBEL:', e2)
        return 1


if __name__ == '__main__':
    sys.exit(main())
