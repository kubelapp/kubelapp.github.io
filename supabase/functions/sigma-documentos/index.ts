// sigma-documentos — Fase 2 SIGMA: genera el Encargo (001) y el Albarán (003)
// rellenos con los datos del parte y firmados con la firma del cliente (asignaciones.firma),
// los sube a Storage e inserta 2 filas en documentos_sigma como 'borrador'.
// Oficina los aprueba en Pasos SIGMA · Documentos y sigma-fotos los sube a SIGMA.
//
// Lanzado por privado.lanzar_documentos() (net.http_post con cabecera x-kubel-secreto).
// Plantillas en el bucket privado 'plantillas': encargo.pdf y albaran.pdf.
//
// Coordenadas medidas y validadas sobre las plantillas (A4 595.3x841.9, origen abajo-izq).

import { createClient } from 'https://esm.sh/@supabase/supabase-js@2';
import { PDFDocument, StandardFonts, rgb } from 'https://esm.sh/pdf-lib@1.17.1';

const URL = Deno.env.get('SUPABASE_URL')!;
const SERVICE = Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!;
const W = 595.3, H = 841.9;
const NEGRO = rgb(0.08, 0.145, 0.227); // #14253a, como la firma del operario
const TXT = rgb(0, 0, 0);

const sb = createClient(URL, SERVICE, { auth: { persistSession: false } });

// ---------- helpers de datos ----------
const limpiar = (s: unknown) => String(s ?? '').trim();
const telLimpio = (t: unknown) => String(t ?? '').replace(/\D/g, '').replace(/^34(?=\d{9}$)/, '');
function pobLimpia(pob: unknown, cp: unknown) {
  let p = limpiar(pob).replace(/^\s*\d{5}\s+/, '');
  if (cp) p = p.replace(new RegExp('^\\s*' + String(cp) + '\\s+'), '');
  return p.trim();
}
const dirCompleta = (p: any) =>
  [limpiar(p.direccion), limpiar(p.codigo_postal), pobLimpia(p.poblacion, p.codigo_postal)]
    .filter(Boolean).join(', ');

function fecha3(d: Date) {
  const dd = String(d.getDate()).padStart(2, '0');
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  return [dd, mm, String(d.getFullYear())];
}

// ---------- dibujo ----------
function mkPut(page: any, font: any) {
  return (x: number, yTop: number, text: string, size = 8) => {
    if (text === null || text === undefined || text === '') return;
    page.drawText(String(text), { x, y: H - yTop, size, font, color: TXT });
  };
}
function wrap(page: any, font: any, text: string, x: number, yTop: number, maxw: number, size: number, lead: number, maxlines = 99) {
  const words = (text || '').split(/\s+/).filter(Boolean);
  let line = '', y = yTop, n = 0;
  const width = (s: string) => font.widthOfTextAtSize(s, size);
  for (const w of words) {
    const t = (line ? line + ' ' : '') + w;
    if (width(t) <= maxw) { line = t; }
    else {
      page.drawText(line, { x, y: H - y, size, font, color: TXT });
      y += lead; n++; line = w;
      if (n >= maxlines - 1) break;
    }
  }
  if (line) page.drawText(line, { x, y: H - y, size, font, color: TXT });
}
function slots(put: any, dd: string, mm: string, yyyy: string, xdd: number, xmm: number, xyy: number, yTop: number, size = 8) {
  put(xdd, yTop, dd, size); put(xmm, yTop, mm, size); put(xyy, yTop, yyyy, size);
}
function check(page: any, fontB: any, x: number, yTop: number, size = 8) {
  page.drawText('X', { x, y: H - yTop, size, font: fontB, color: TXT });
}
// firma: trazos normalizados 0-1 (x derecha, y abajo), ar=w/h. Caja en coords top.
function firma(page: any, strokes: number[][][], ar: number, x0: number, y0Top: number, x1: number, y1Top: number, grosor = 1.4) {
  if (!strokes || !strokes.length) return;
  const bx = x0, by = H - y1Top, bw = x1 - x0, bh = y1Top - y0Top;
  const boxar = bw / bh;
  let dw: number, dh: number;
  if (ar >= boxar) { dw = bw; dh = bw / ar; } else { dh = bh; dw = bh * ar; }
  const ox = bx + (bw - dw) / 2, oy = by + (bh - dh) / 2;
  for (const tr of strokes) {
    for (let i = 1; i < tr.length; i++) {
      const [ax, ay] = tr[i - 1], [cx, cy] = tr[i];
      page.drawLine({
        start: { x: ox + ax * dw, y: oy + (1 - ay) * dh },
        end: { x: ox + cx * dw, y: oy + (1 - cy) * dh },
        thickness: grosor, color: NEGRO, lineCap: 1,
      });
    }
  }
}

// ---------- generación ----------
async function plantilla(nombre: string) {
  const { data, error } = await sb.storage.from('plantillas').download(nombre);
  if (error || !data) throw new Error('No se pudo leer la plantilla ' + nombre + ': ' + (error?.message || ''));
  return new Uint8Array(await data.arrayBuffer());
}

async function genEncargo(tpl: Uint8Array, p: any, fstr: number[][][], far: number, f: string[]) {
  const doc = await PDFDocument.load(tpl);
  const page = doc.getPages()[0];
  const font = await doc.embedFont(StandardFonts.Helvetica);
  const fontB = await doc.embedFont(StandardFonts.HelveticaBold);
  const put = mkPut(page, font);
  const [dd, mm, yy] = f;
  slots(put, dd, mm, yy, 189, 205, 222, 129);
  put(460, 128, telLimpio(p.telefono));
  put(270, 151, limpiar(p.asegurado));
  put(270, 173, dirCompleta(p));
  put(24, 243, limpiar(p.aseguradora));
  put(307, 243, limpiar(p.numero_servicio));
  slots(put, dd, mm, yy, 507, 536, 554, 271);
  // TRABAJOS A REALIZAR: se deja en blanco (no se rellena la descripción)
  put(150, 441, dirCompleta(p));
  check(page, fontB, 26.5, 479); check(page, fontB, 26.5, 499); check(page, fontB, 26.5, 518);
  put(24, 582, limpiar(p.asegurado));
  firma(page, fstr, far, 20, 620, 282, 661);
  return await doc.save();
}

async function genAlbaran(tpl: Uint8Array, p: any, fstr: number[][][], far: number, f: string[], hora: string) {
  const doc = await PDFDocument.load(tpl);
  const page = doc.getPages()[0];
  const font = await doc.embedFont(StandardFonts.Helvetica);
  const fontB = await doc.embedFont(StandardFonts.HelveticaBold);
  const put = mkPut(page, font);
  const [dd, mm, yy] = f;
  slots(put, dd, mm, yy, 70, 95, 116, 109);
  put(245, 109, limpiar(p.numero_servicio));
  put(205, 150, '72A2675'); // Nº PROFESIONAL fijo
  put(460, 158, telLimpio(p.telefono));
  put(270, 182, limpiar(p.asegurado));
  put(270, 204, dirCompleta(p));
  slots(put, dd, mm, yy, 114, 133, 151, 278); // inicio (barras x129/148)
  slots(put, dd, mm, yy, 503, 528, 548, 278); // fin
  // tabla CÓDIGOS/CONCEPTOS/IMPORTES en blanco
  put(302, 531, limpiar(p.asegurado));
  firma(page, fstr, far, 300, 538, 558, 567);
  check(page, fontB, 281, 699); // ¿HAN FINALIZADO? SÍ
  put(455, 702, `${dd}/${mm}/${yy}`); // PRIMERA VISITA fecha
  put(455, 717, hora || '');          // PRIMERA VISITA hora
  return await doc.save();
}

async function subir(parteId: string, bytes: Uint8Array) {
  const ruta = `sigma/${parteId}/docs/${crypto.randomUUID()}.pdf`;
  const { error } = await sb.storage.from('fotos').upload(ruta, bytes, { contentType: 'application/pdf', upsert: false });
  if (error) throw new Error('Subida a Storage: ' + error.message);
  return ruta;
}

async function procesarParte(parteId: string) {
  const { data: p } = await sb.from('partes').select('*').eq('id', parteId).single();
  if (!p || Number(p.compania_id) !== 1) return;
  // última visita hecha con firma
  const { data: asigs } = await sb.from('asignaciones')
    .select('id, fecha, hora, firma, estado, creado_en')
    .eq('parte_id', parteId).not('firma', 'is', null)
    .order('fecha', { ascending: false }).order('creado_en', { ascending: false }).limit(1);
  const a = asigs && asigs[0];
  if (!a || !a.firma) return;
  // ya generados?
  const { count } = await sb.from('documentos_sigma').select('id', { count: 'exact', head: true })
    .eq('parte_id', parteId).in('tipo_codigo', ['145', 'ALB']);
  if ((count ?? 0) > 0) return;

  const firmaObj = a.firma as any;
  const fstr = (firmaObj.trazos || []) as number[][][];
  const far = Number(firmaObj.ar) || 2.5;
  const f = fecha3(a.fecha ? new Date(a.fecha + 'T00:00:00') : new Date());
  const hora = a.hora ? String(a.hora).slice(0, 5) : '';

  const [tplEnc, tplAlb] = await Promise.all([plantilla('encargo.pdf'), plantilla('albaran.pdf')]);
  const encPdf = await genEncargo(tplEnc, p, fstr, far, f);
  const albPdf = await genAlbaran(tplAlb, p, fstr, far, f, hora);
  const rutaEnc = await subir(parteId, encPdf);
  const rutaAlb = await subir(parteId, albPdf);

  const base = { parte_id: parteId, comentario: null, mime: 'application/pdf', sigma_estado: 'borrador', sigma_intentos: 0, creado_en: new Date().toISOString() };
  const { error: insErr } = await sb.from('documentos_sigma').insert([
    { ...base, tipo_codigo: '145', tipo_nombre: 'Presupuesto estadístico/encargo', ruta: rutaEnc, nombre: `encargo_${p.numero_servicio}.pdf`, tamano: encPdf.length },
    { ...base, tipo_codigo: 'ALB', tipo_nombre: 'Albarán', ruta: rutaAlb, nombre: `albaran_${p.numero_servicio}.pdf`, tamano: albPdf.length },
  ]);
  if (insErr) throw new Error('Insert documentos_sigma: ' + insErr.message);
  await sb.from('partes').update({ sigma_docs_pedir: null, sigma_docs_en: new Date().toISOString(), sigma_docs_error: null }).eq('id', parteId);
}

Deno.serve(async (req) => {
  // auth por secreto compartido (igual que sigma-fotos: cabecera x-kubel-secreto)
  const secreto = req.headers.get('x-kubel-secreto') || '';
  const esperado = Deno.env.get('NOTIF_SECRETO') || Deno.env.get('KUBEL_SECRETO');
  if (esperado && secreto !== esperado) return new Response('no', { status: 401 });

  let body: any = {};
  try { body = await req.json(); } catch { /* vacío */ }

  let partes: string[] = [];
  if (body.parte_id) partes = [body.parte_id];
  else {
    const { data } = await sb.from('partes').select('id').eq('compania_id', 1).not('sigma_docs_pedir', 'is', null).limit(20);
    partes = (data || []).map((x: any) => x.id);
  }

  const res: any[] = [];
  for (const id of partes) {
    try { await procesarParte(id); res.push({ id, ok: true }); }
    catch (e) {
      res.push({ id, ok: false, error: String(e?.message || e) });
      try { await sb.from('partes').update({ sigma_docs_error: String(e?.message || e), sigma_docs_pedir: null }).eq('id', id); } catch { /* */ }
    }
  }
  return new Response(JSON.stringify({ procesados: res }), { headers: { 'Content-Type': 'application/json' } });
});
