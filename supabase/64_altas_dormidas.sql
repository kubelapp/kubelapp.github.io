-- KUBEL · SQL 64 (30/12/2026) · Paso 4 de «✅ Pasos SIGMA»: Altas y dormidas desde KUBEL.
-- La pestaña «Alta de una reparación - Dormidas» del portal (altareparacion.php) es un web component
-- <multiasistencia-alta-dormidas> con el MISMO API JSON (plataforma-smart.com/me, Bearer ut, Version 3.0.0)
-- que el Repaso y la Confirmación. Tres bloques:
--   · Gremios implicados   → POST guilds-involved                         (solo lectura)
--   · Dormidas             → POST asleep-initial-data / asleep-action     (activar=1 / anular=0)
--   · Alta de un gremio    → POST registration-of-repairs-initial-data / -action
-- LECTURA: el robot sigma-fotos la hace (como la Confirmación), cuando la oficina pulsa «↻ Leer de SIGMA»
--          (partes.sigma_altas_pedir) o tras confirmar un servicio (detección automática de dormidas).
-- ESCRITURA: va por la cola sigma_envios (tipo 'altas', payload en altas_datos) y la manda sigma-sync.

alter table public.partes
  add column if not exists sigma_altas jsonb,              -- lo último que leyó el robot (gremios, dormidas, opciones de alta)
  add column if not exists sigma_altas_en timestamptz,
  add column if not exists sigma_altas_pedir timestamptz;  -- la oficina ha pedido «Leer de SIGMA»

-- El payload de la acción (dormida o alta de gremio) tal cual lo arma la oficina; lo reenvía sigma-sync
alter table public.sigma_envios
  add column if not exists altas_datos jsonb;

-- La restricción de 'tipo' no incluía 'altas' (sí 'repaso','informar_cita','tramitacion','confirmacion'): se amplía
alter table public.sigma_envios drop constraint if exists sigma_envios_tipo_check;
alter table public.sigma_envios add constraint sigma_envios_tipo_check
  check (tipo = any (array['repaso','informar_cita','tramitacion','confirmacion','altas']));

-- «↻ Leer de SIGMA» del paso 4 (solo lectura en el portal). Reusa el robot de lecturas sigma-fotos.
create or replace function public.leer_altas_sigma(parte uuid) returns void
language plpgsql security definer set search_path = public, privado as $$
begin
  if not public.es_oficina() then raise exception 'Solo la oficina'; end if;
  update public.partes set sigma_altas_pedir = now() where id = parte and sigma_cuenta is not null;
  perform privado.lanzar_fotos(true);
end $$;
revoke all on function public.leer_altas_sigma(uuid) from public, anon;
grant execute on function public.leer_altas_sigma(uuid) to authenticated;

-- El robot sigma-fotos se lanza también si hay una lectura de Altas/dormidas pedida (se añade sigma_altas_pedir al guardián)
create or replace function privado.lanzar_fotos(forzar boolean default false) returns void
language plpgsql security definer set search_path = public, privado, extensions as $$
declare s text;
begin
  if not forzar
     and not exists (select 1 from public.fotos where sigma_estado in ('aprobado','enviando'))
     and not exists (select 1 from public.documentos_sigma where sigma_estado in ('aprobado','enviando'))
     and not exists (select 1 from public.partes where sigma_fotos_pedir is not null or sigma_confir_pedir is not null or sigma_altas_pedir is not null) then return; end if;
  select valor into s from privado.ajustes where clave = 'notif_secreto';
  perform net.http_post(
    url := 'https://hytmotuhdxbzpustnlzx.supabase.co/functions/v1/sigma-fotos',
    body := '{}'::jsonb,
    headers := jsonb_build_object('Content-Type', 'application/json', 'x-kubel-secreto', s),
    timeout_milliseconds := 150000);
end $$;

-- Acción de Altas/dormidas desde la ficha: encola un envío tipo 'altas' y lo aprueba (dispara sigma-sync).
--   datos.subtipo = 'dormida' | 'alta'
--   datos.payload = lo que espera el componente (asleep-action o registration-of-repairs-action), armado por la oficina
--   datos.resumen = texto corto para mostrar en la bandeja/ficha
create or replace function public.accionar_altas_sigma(parte uuid, datos jsonb)
returns uuid language plpgsql security definer set search_path = public as $$
declare eid uuid; p record;
begin
  if not public.es_oficina() then raise exception 'Solo la oficina'; end if;
  select id, estado, sigma_cuenta into p from public.partes where id = parte;
  if p.id is null or p.sigma_cuenta is null then raise exception 'El servicio no es de SIGMA'; end if;
  if p.estado in ('cerrado', 'anulado') then raise exception 'El servicio está %', p.estado; end if;
  if datos->>'subtipo' not in ('dormida', 'alta') then raise exception 'Acción de altas/dormidas desconocida'; end if;
  if exists (select 1 from public.sigma_envios where parte_id = parte and tipo = 'altas' and estado in ('aprobado', 'enviando')) then
    raise exception 'Ya hay una acción de altas/dormidas de este servicio enviándose a SIGMA';
  end if;
  insert into public.sigma_envios (parte_id, tipo, origen, estado, altas_datos, comentario, creado_por)
    values (parte, 'altas', 'manual', 'aprobado', datos, coalesce(datos->>'resumen', ''), auth.uid())
    returning id into eid;  -- estado 'aprobado' dispara sigma-sync (trigger sigma_envios_disparar)
  return eid;
end $$;
revoke all on function public.accionar_altas_sigma(uuid, jsonb) from public, anon;
grant execute on function public.accionar_altas_sigma(uuid, jsonb) to authenticated;

notify pgrst, 'reload schema';
