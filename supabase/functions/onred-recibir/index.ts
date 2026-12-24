// KUBEL — onred-recibir (v6, 24/12/2026). v6: ESCRIBIR citas en el portal (SQL 62). En la ronda 1 devuelve `citar` (las
// citas 'pendiente' de onred_citas, máx. 10, y las marca 'enviando'); en la ronda 2 recoge `resultados_citas` { <id>: { ok, mensaje } | { error } }
// y marca cada cita 'hecho' / 'error'; al establecer/cambiar bien actualiza, de forma optimista, partes.onred_cita (y onred_lista='citado' tras establecer).
// v5: la ficha trae «Personas Relacionadas» (lector v8) → ficha.personas; los teléfonos los vuelca privado.onred_volcar (SQL 55). v4: pide al lector la «Valoración» de los servicios OnRed con línea de
// Facturación sin liquidar (privado.onred_valorar, SQL 46), la lee (leerValoracion) y la vuelca en partes.onred_importe
// (privado.onred_valoracion_volcar) → importe en Facturación. v3: guarda el error de una ficha aunque el servicio no esté aún en
// onred_servicios y dice al lector qué versión debe tener (privado.ajustes 'onred_lector_commit'). v2: vuelca en Servicios (privado.onred_volcar, SQL 42), pide también las
// fichas de los servicios OnRed abiertos que ya no salen en las listas (para cerrarlos) y avisa a la oficina.
// v1: Recibe del «lector» del servidor kubel-onred (Clouding, Barcelona)
// las páginas de ONRED que KUBEL no puede descargar (ONRED solo admite conexiones desde España),
// las analiza y las guarda en onred_servicios / onred_lecturas (SQL 41). Nunca escribe en el portal.
//
// Toda la lectura de las páginas se hace AQUÍ; el lector solo descarga y reenvía.
//  Ronda 1: POST { lector, ronda: 1, profesional, segundos, listas: { pendiente_cita, citado, en_curso } (html) }
//           → { ok, lectura, nuevos, desaparecidos, pedir: [nº…], valorar: [nº…] }  (fichas que quiere: las de las listas y las
//             de los que dejaron de salir hace < 3 días, para saber cómo acabaron; máx. 40, las más antiguas antes)
//  Ronda 2: POST { lector, ronda: 2, lectura, segundos, fichas: { <nº>: html | { error } },
//                  valoraciones: { <nº>: html | { error } } }  (en tandas)
//  Error:   POST { lector, profesional?, segundos, error }  (no pudo entrar o descargar)
// Autenticación: cabecera x-onred-lector (su huella SHA-256 está en privado.ajustes 'onred_lector_hash')
// o x-kubel-secreto (pruebas desde la BD).
import postgres from 'npm:postgres@3.4.4';
import { leerFicha, leerLista, leerValoracion, type Fila } from '../_onred/leer.ts';

const LISTAS = ['pendiente_cita', 'citado', 'en_curso'] as const;
const sql = postgres(Deno.env.get('SUPABASE_DB_URL')!, { max: 1, prepare: false });
const json = (o: unknown, status = 200) => new Response(JSON.stringify(o), { status, headers: { 'Content-Type': 'application/json' } });

async function huella(t: string) {
  const b = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(t)));
  return [...b].map((x) => x.toString(16).padStart(2, '0')).join('');
}

async function autorizado(req: Request) {
  const filas = await sql`select clave, valor from privado.ajustes where clave in ('onred_lector_hash', 'notif_secreto')`;
  const a = Object.fromEntries(filas.map((f) => [f.clave, f.valor]));
  const lector = req.headers.get('x-onred-lector');
  if (lector && a.onred_lector_hash && (await huella(lector.trim())) === a.onred_lector_hash) return true;
  const s = req.headers.get('x-kubel-secreto');
  return !!(s && a.notif_secreto && s === a.notif_secreto);
}

async function avisar(nuevo: Record<string, unknown>) {
  try {
    const [a] = await sql`select valor from privado.ajustes where clave = 'notif_secreto'`;
    await fetch(Deno.env.get('SUPABASE_URL') + '/functions/v1/notificar', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'x-kubel-secreto': a.valor },
      body: JSON.stringify({ tabla: 'onred', evento: 'resumen', nuevo }), signal: AbortSignal.timeout(20000),
    });
  } catch (err) { console.error('avisar', (err as Error).message); }
}

type Cuerpo = {
  lector?: string; ronda?: number; lectura?: number; profesional?: string; segundos?: number; error?: string;
  listas?: Record<string, string>; fichas?: Record<string, string | { error: string }>;
  valoraciones?: Record<string, string | { error: string }>;
  resultados_citas?: Record<string, { ok?: boolean; mensaje?: string; error?: string } | string>;
};

Deno.serve(async (req) => {
  if (req.method !== 'POST') return json({ ok: false, error: 'Solo POST' }, 405);
  if (!(await autorizado(req))) return new Response('no', { status: 401 });
  let c: Cuerpo;
  try { c = await req.json(); } catch { return json({ ok: false, error: 'JSON no válido' }, 400); }
  const ronda = c.ronda === 2 ? 2 : 1;
  const base = { lector: c.lector ?? null, profesional: c.profesional ?? null, segundos: c.segundos ?? null };

  // El lector no pudo entrar o descargar: solo se apunta
  if (c.error) {
    const [ant] = await sql`select ok from public.onred_lecturas order by id desc limit 1`;
    await sql`insert into public.onred_lecturas (ok, error, profesional, lector, segundos)
              values (false, ${c.error.slice(0, 1000)}, ${base.profesional}, ${base.lector}, ${base.segundos})`;
    if (!ant || ant.ok) await avisar({ error: c.error.slice(0, 200) }); // solo la primera vez que falla
    return json({ ok: true, apuntado: 'error' });
  }

  // 1) Listas (solo en la ronda 1, y deben venir las tres para poder decir qué ha desaparecido)
  const filas = new Map<string, Fila>();
  const cuenta: Record<string, number> = {};
  let listasCompletas = false;
  if (ronda === 1) {
    try {
      for (const l of LISTAS) {
        const html = c.listas?.[l];
        if (typeof html !== 'string') throw new Error(`Falta la lista ${l}`);
        const fs = leerLista(html, l);
        cuenta[l] = fs.length;
        for (const f of fs) if (!filas.has(f.numero)) filas.set(f.numero, f);
      }
      listasCompletas = true;
    } catch (err) {
      await sql`insert into public.onred_lecturas (ok, error, profesional, lector, listas, segundos)
                values (false, ${(err as Error).message}, ${base.profesional}, ${base.lector}, ${sql.json(cuenta)}, ${base.segundos})`;
      return json({ ok: false, error: (err as Error).message });
    }
  }

  // 2) Fichas
  const fichas = new Map<string, { ficha?: unknown; error?: string }>();
  for (const [numero, v] of Object.entries(c.fichas ?? {})) {
    if (!/^\d{6,8}$/.test(numero)) continue;
    if (typeof v !== 'string') { fichas.set(numero, { error: String(v?.error ?? 'sin página').slice(0, 500) }); continue; }
    try { fichas.set(numero, { ficha: leerFicha(v) }); }
    catch (err) { fichas.set(numero, { error: (err as Error).message }); }
  }

  // 2b) Valoraciones (importe de Facturación)
  const valoraciones = new Map<string, { valoracion?: unknown; error?: string }>();
  for (const [numero, v] of Object.entries(c.valoraciones ?? {})) {
    if (!/^\d{6,8}$/.test(numero)) continue;
    if (typeof v !== 'string') { valoraciones.set(numero, { error: String(v?.error ?? 'sin página').slice(0, 500) }); continue; }
    try { valoraciones.set(numero, { valoracion: leerValoracion(v) }); }
    catch (err) { valoraciones.set(numero, { error: (err as Error).message }); }
  }

  // 3) Guardar
  const r = await sql.begin(async (tx) => {
    const antes = new Set((await tx`select numero from public.onred_servicios where lista is not null`).map((x) => x.numero as string));
    const existentes = new Set((await tx`select numero from public.onred_servicios`).map((x) => x.numero as string));
    let nuevos = 0;
    for (const f of filas.values()) {
      if (!existentes.has(f.numero)) nuevos++;
      await tx`insert into public.onred_servicios (numero, lista, columnas, visto_en, desaparecido_en)
               values (${f.numero}, ${f.lista}, ${tx.json(f.columnas)}, now(), null)
               on conflict (numero) do update set lista = excluded.lista, columnas = excluded.columnas,
                 visto_en = now(), desaparecido_en = null
               where onred_servicios.lista is distinct from excluded.lista
                  or onred_servicios.columnas is distinct from excluded.columnas
                  or onred_servicios.desaparecido_en is not null`;
    }
    let desaparecidos = 0;
    const tocados: string[] = [...filas.keys(), ...fichas.keys()];
    if (listasCompletas) {
      const fuera = [...antes].filter((n) => !filas.has(n));
      if (fuera.length) {
        await tx`update public.onred_servicios set lista = null, desaparecido_en = now() where numero in ${tx(fuera)}`;
        desaparecidos = fuera.length;
        tocados.push(...fuera);
      }
    }
    let nFichas = 0;
    for (const [numero, f] of fichas) {
      if (f.ficha) {
        nFichas++;
        await tx`insert into public.onred_servicios (numero, ficha, ficha_en, ficha_error)
                 values (${numero}, ${tx.json(f.ficha as Record<string, unknown>)}, now(), null)
                 on conflict (numero) do update set ficha = excluded.ficha, ficha_en = now(), ficha_error = null
                 where onred_servicios.ficha is distinct from excluded.ficha or onred_servicios.ficha_error is not null`;
      } else {
        // También si aún no existe (p. ej. servicio dado de alta a mano que ONRED ya no enseña): así se ve el motivo
        await tx`insert into public.onred_servicios (numero, ficha_error) values (${numero}, ${f.error ?? null})
                 on conflict (numero) do update set ficha_error = excluded.ficha_error`;
      }
    }
    for (const [numero, v] of valoraciones) {
      // valoracion_en = último intento (bien o mal): KUBEL no la vuelve a pedir hasta 3 h después
      if (v.valoracion) {
        await tx`insert into public.onred_servicios (numero, valoracion, valoracion_en, valoracion_error)
                 values (${numero}, ${tx.json(v.valoracion as Record<string, unknown>)}, now(), null)
                 on conflict (numero) do update set valoracion = excluded.valoracion, valoracion_en = now(), valoracion_error = null`;
      } else {
        await tx`insert into public.onred_servicios (numero, valoracion_en, valoracion_error) values (${numero}, now(), ${v.error ?? null})
                 on conflict (numero) do update set valoracion_en = now(), valoracion_error = excluded.valoracion_error`;
      }
    }
    // 2c) Resultados de las citas que el lector ha intentado escribir en el portal (SQL 62)
    let citasHechas = 0, citasFallo = 0;
    for (const [id, v] of Object.entries(c.resultados_citas ?? {})) {
      if (!/^[0-9a-f-]{36}$/.test(id)) continue;
      const ok = typeof v === 'object' && v !== null && v.ok === true;
      const msg = (typeof v === 'object' && v !== null ? (ok ? v.mensaje : v.error) : String(v)) ?? null;
      const [fila] = await tx`update public.onred_citas
        set estado = ${ok ? 'hecho' : 'error'}, resultado = ${msg ? String(msg).slice(0, 500) : null}
        where id = ${id}::uuid and estado = 'enviando'
        returning parte_id, accion, fecha, desde, hasta`;
      if (!fila) continue;
      if (ok) {
        citasHechas++;
        // Optimista: la cita ya está en ONRED. Se refleja en la ficha hasta la próxima lectura de las listas.
        const cita = `${String(fila.fecha).split('-').reverse().join('/')} ${String(fila.desde).padStart(2, '0')}:00 - ${String(fila.hasta).padStart(2, '0')}:00`;
        if (fila.accion === 'establecer') {
          await tx`update public.partes set onred_cita = ${cita}, onred_lista = 'citado', onred_en_curso = true
                   where id = ${fila.parte_id} and estado not in ('cerrado', 'anulado')`;
        } else {
          await tx`update public.partes set onred_cita = ${cita}
                   where id = ${fila.parte_id} and estado not in ('cerrado', 'anulado')`;
        }
      } else citasFallo++;
    }

    if (ronda === 2) {
      // Suma las fichas a la lectura de la ronda 1
      if (c.lectura) await tx`update public.onred_lecturas set fichas = coalesce(fichas, 0) + ${nFichas},
                                segundos = coalesce(${base.segundos}, segundos) where id = ${c.lectura}`;
      return { fichas: nFichas, citasHechas, citasFallo, pedir: [] as string[], tocados };
    }
    // Fichas que quiere KUBEL: todas las de las listas y las de los que dejaron de salir hace < 3 días (cada 6 h)
    // y las de los servicios OnRed de KUBEL aún abiertos que no salen en las listas (alta a mano o desaparecidos),
    // cada 6 h, para saber si ONRED los ha terminado, cerrado o anulado
    const pedir = (await tx`select numero, ficha_en from public.onred_servicios
                  where lista is not null
                     or (desaparecido_en > now() - interval '3 days' and (ficha_en is null or ficha_en < now() - interval '6 hours'))
                  union
                  select p.numero_servicio, s.ficha_en from public.partes p
                  left join public.onred_servicios s on s.numero = p.numero_servicio
                  where p.compania_id = 4 and p.estado not in ('cerrado', 'anulado') and p.numero_servicio ~ '^[0-9]{6,8}$'
                    and coalesce(s.lista, '') = '' and (s.ficha_en is null or s.ficha_en < now() - interval '6 hours')
                    and s.ficha_error is null   -- ONRED no enseña la ficha de los ya terminados: no insistir
                  order by 2 nulls first limit 40`).map((x) => x.numero as string);
    const [{ valorar }] = await tx`select privado.onred_valorar(12) as valorar`;
    // Si una pasada murió dejando citas en 'enviando' sin reportar, se recuperan a 'pendiente' (las pasadas no se solapan).
    await tx`update public.onred_citas set estado = 'pendiente'
             where estado = 'enviando' and enviado_en < now() - interval '15 minutes'`;
    // Citas que la oficina quiere escribir en ONRED (SQL 62): las 'pendiente', máx. 10; se marcan 'enviando'
    // para que el lector las ejecute esta pasada y no se reenvíen en la siguiente.
    const citar = (await tx`select id, numero_servicio as numero, accion, to_char(fecha, 'YYYY-MM-DD') as fecha,
                                   desde, hasta, motivo, coalesce(comentario, '') as comentario
                            from public.onred_citas where estado = 'pendiente' order by creado_en limit 10`)
      .map((x) => ({ id: x.id, numero: x.numero, accion: x.accion, fecha: x.fecha, desde: x.desde, hasta: x.hasta, motivo: x.motivo, comentario: x.comentario }));
    if (citar.length) {
      await tx`update public.onred_citas set estado = 'enviando', enviado_en = now(), intentos = intentos + 1
               where id in ${tx(citar.map((x) => x.id))}`;
    }
    const [l] = await tx`insert into public.onred_lecturas (ok, profesional, lector, listas, fichas, nuevos, desaparecidos, segundos)
             values (true, ${base.profesional}, ${base.lector}, ${tx.json(cuenta)}, 0, ${nuevos}, ${desaparecidos}, ${base.segundos})
             returning id`;
    // Versión del lector que debe tener el servidor (commit del repo); el lector se actualiza solo si no coincide
    const [vc] = await tx`select valor from privado.ajustes where clave = 'onred_lector_commit'`;
    return { lectura: l.id as number, nuevos, desaparecidos, pedir, valorar: valorar as string[], citar, tocados, lector_commit: (vc?.valor as string) ?? null };
  });

  // 4) Volcar en Servicios y avisar a la oficina
  const { tocados, ...resto } = r;
  let volcado: { nuevos: unknown[]; cerrados: unknown[]; unidos: unknown[] } | null = null;
  if (tocados.length) {
    const [v] = await sql`select privado.onred_volcar(${sql.array(tocados)}::text[]) as v`;
    volcado = v.v;
    if (volcado && (volcado.nuevos.length || volcado.cerrados.length)) await avisar({ nuevos: volcado.nuevos, cerrados: volcado.cerrados });
  }
  let valorados: number | null = null;
  const conValoracion = [...valoraciones].filter(([, v]) => v.valoracion).map(([n]) => n);
  if (conValoracion.length) {
    const [v] = await sql`select privado.onred_valoracion_volcar(${sql.array(conValoracion)}::text[]) as n`;
    valorados = v.n as number;
  }
  return json({ ok: true, ...resto, volcado, valoraciones: valoraciones.size, valorados });
});
