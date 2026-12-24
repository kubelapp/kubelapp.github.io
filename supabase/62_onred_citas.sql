-- KUBEL — SQL 62 (24/12/2026): ONRED fase 2 — ESCRIBIR citas en el portal desde KUBEL.
-- Hasta ahora ONRED era solo lectura. Esto añade una COLA (onred_citas) de citas que el lector del VPS
-- ejecuta en el portal (varios postbacks) y cuyo resultado devuelve; onred-recibir marca cada cita
-- hecha/con error. NADA se escribe en ONRED sin su fila en esta cola (como en SIGMA con sigma_envios).
--
-- Dos acciones (decidido con el usuario):
--   · «establecer» — 1ª cita, AUTOMÁTICA al asignar una visita a un servicio ONRED «Pendiente de cita»
--     (disparador de abajo). Sin motivo (el portal no lo pide en «Establecer Cita»).
--   · «cambiar»    — servicios ya citados; lo encola la oficina eligiendo el MOTIVO (1..7) con el RPC
--     onred_cambiar_cita. El portal («Cambiar Cita») sí exige motivo.
-- La HORA de la visita de KUBEL se convierte a la FRANJA de ONRED que la contiene (Desde en punto,
-- Hasta = Desde+1 h; solo 8..20). Sin hora válida = NO se cita (la oficina avisa).
-- El «estado del portal correcto» lo da partes.onred_lista: establecer solo en 'pendiente_cita';
-- cambiar solo cuando ya está citado. Si onred_lista va desfasado, el lector no encontrará la fila en
-- la lista y la cita quedará en 'error' (sin escribir nada mal en el portal).

create table if not exists public.onred_citas (
  id              uuid primary key default gen_random_uuid(),
  parte_id        uuid not null references public.partes(id) on delete cascade,
  numero_servicio text not null,
  accion          text not null check (accion in ('establecer', 'cambiar')),
  fecha           date not null,
  desde           int  not null check (desde between 8 and 20),   -- franja: hora entera de inicio
  hasta           int  not null check (hasta between 9 and 21),   -- = desde + 1
  motivo          int  check (motivo between 1 and 7),            -- solo «cambiar»; «establecer» sin motivo
  comentario      text,
  estado          text not null default 'pendiente'
                  check (estado in ('pendiente', 'enviando', 'hecho', 'error', 'descartado')),
  resultado       text,                                           -- mensaje del portal o del error
  intentos        int  not null default 0,
  asignacion_id   uuid references public.asignaciones(id) on delete set null,
  creado_en       timestamptz not null default now(),
  enviado_en      timestamptz,
  actualizado_en  timestamptz not null default now()
);
-- Una sola cita SIN resolver por servicio: al re-planificar antes de que pase el lector se ACTUALIZA, no se duplica.
create unique index if not exists onred_citas_pendiente_por_parte
  on public.onred_citas (parte_id) where estado = 'pendiente';
create index if not exists onred_citas_cola
  on public.onred_citas (estado, creado_en) where estado in ('pendiente', 'enviando', 'error');

create trigger onred_citas_actualizado_en before update on public.onred_citas
  for each row execute function public.tocar_actualizado_en();

alter table public.onred_citas enable row level security;
drop policy if exists "oficina gestiona citas onred" on public.onred_citas;
create policy "oficina gestiona citas onred" on public.onred_citas
  for all to authenticated using (public.es_oficina()) with check (public.es_oficina());
-- (el lector / onred-recibir entran con service_role, que ignora RLS)
alter publication supabase_realtime add table public.onred_citas;

-- Hora (time) → franja entera 8..20 que la contiene; null si cae fuera (no se puede citar en ONRED).
create or replace function privado.onred_franja(h time) returns int language sql immutable as $$
  select case
    when h is null then null
    when floor(extract(hour from h))::int between 8 and 20 then floor(extract(hour from h))::int
    else null end $$;

-- Encolar / refrescar una cita. Respeta la fila 'pendiente' viva (la actualiza en vez de duplicar).
-- Devuelve el id de la cita o null si no procede (parte no ONRED, franja nula, etc.).
create or replace function privado.onred_encolar(
  p_parte uuid, p_accion text, p_fecha date, p_desde int, p_motivo int,
  p_comentario text, p_asignacion uuid) returns uuid
language plpgsql security definer set search_path = public, privado as $$
declare v_num text; v_id uuid;
begin
  if p_desde is null or p_fecha is null then return null; end if;
  if p_desde < 8 or p_desde > 20 then return null; end if;
  select numero_servicio into v_num from public.partes where id = p_parte and compania_id = 4;
  if v_num is null then return null; end if;
  select id into v_id from public.onred_citas where parte_id = p_parte and estado = 'pendiente' limit 1;
  if v_id is not null then
    update public.onred_citas
       set accion = p_accion, fecha = p_fecha, desde = p_desde, hasta = p_desde + 1,
           motivo = case when p_accion = 'cambiar' then p_motivo end,
           comentario = p_comentario, asignacion_id = coalesce(p_asignacion, asignacion_id),
           resultado = null
     where id = v_id;
    return v_id;
  end if;
  insert into public.onred_citas (parte_id, numero_servicio, accion, fecha, desde, hasta, motivo, comentario, asignacion_id)
  values (p_parte, v_num, p_accion, p_fecha, p_desde, p_desde + 1,
          case when p_accion = 'cambiar' then p_motivo end, p_comentario, p_asignacion)
  returning id into v_id;
  return v_id;
end; $$;
revoke execute on function privado.onred_encolar(uuid, text, date, int, int, text, uuid) from public, anon, authenticated;

-- Disparador: al asignar o mover una VISITA de un servicio ONRED se encola la 1ª cita (establecer).
--  · servicio «Pendiente de cita» (onred_lista='pendiente_cita') → ESTABLECER automática, sin motivo.
--  · servicio ya citado / en curso → el CAMBIO lo encola la oficina con motivo (onred_cambiar_cita), no aquí.
--  · sin hora válida (8..20), o cerrado/anulado, o no ONRED, o visita hecha/no_realizada → no se encola.
create or replace function privado.onred_cita_al_asignar() returns trigger
language plpgsql security definer set search_path = public, privado as $$
declare p record; d int;
begin
  if new.tipo <> 'visita' then return new; end if;
  if tg_op = 'UPDATE' and new.fecha is not distinct from old.fecha
     and new.hora is not distinct from old.hora then return new; end if;
  if new.estado in ('hecho', 'no_realizado') then return new; end if;
  select compania_id, estado, onred_lista into p from public.partes where id = new.parte_id;
  if p.compania_id is distinct from 4 or p.estado in ('cerrado', 'anulado') then return new; end if;
  if p.onred_lista is distinct from 'pendiente_cita' then return new; end if;  -- los cambios los encola la oficina
  d := privado.onred_franja(new.hora);
  if d is null then return new; end if;   -- sin hora válida: la oficina avisa, no se cita
  -- La cita es secundaria: si algo falla al encolar, no se impide guardar la visita.
  begin
    perform privado.onred_encolar(new.parte_id, 'establecer', new.fecha, d, null, null, new.id);
  exception when others then raise warning 'onred_cita_al_asignar: %', sqlerrm;
  end;
  return new;
end; $$;

drop trigger if exists asignaciones_onred_cita on public.asignaciones;
create trigger asignaciones_onred_cita
  after insert or update of fecha, hora, estado on public.asignaciones
  for each row execute function privado.onred_cita_al_asignar();

-- RPC para la oficina: CAMBIAR la cita de un servicio ya citado, con motivo (1..7) y comentario opcional.
-- Devuelve jsonb {ok, id, desde, hasta, fecha} o {ok:false, error}.
create or replace function public.onred_cambiar_cita(
  p_parte uuid, p_fecha date, p_hora time, p_motivo int, p_comentario text default null)
returns jsonb language plpgsql security definer set search_path = public, privado as $$
declare p record; d int; v_id uuid;
begin
  if not public.es_oficina() then raise exception 'Solo oficina'; end if;
  select compania_id, estado, numero_servicio into p from public.partes where id = p_parte;
  if p.compania_id is distinct from 4 then return jsonb_build_object('ok', false, 'error', 'El servicio no es de ONRED'); end if;
  if p.estado in ('cerrado', 'anulado') then return jsonb_build_object('ok', false, 'error', 'Servicio ' || p.estado); end if;
  if p_motivo is null or p_motivo < 1 or p_motivo > 7 then
    return jsonb_build_object('ok', false, 'error', 'Falta el motivo del cambio (1..7)'); end if;
  d := privado.onred_franja(p_hora);
  if d is null then
    return jsonb_build_object('ok', false, 'error', 'La visita no tiene una hora dentro de 8:00–20:00: sin franja no se puede citar'); end if;
  v_id := privado.onred_encolar(p_parte, 'cambiar', p_fecha, d, p_motivo, left(coalesce(p_comentario, ''), 100), null);
  if v_id is null then return jsonb_build_object('ok', false, 'error', 'No se pudo encolar la cita'); end if;
  return jsonb_build_object('ok', true, 'id', v_id, 'desde', d, 'hasta', d + 1, 'fecha', p_fecha);
end; $$;
revoke execute on function public.onred_cambiar_cita(uuid, date, time, int, text) from public, anon;
grant execute on function public.onred_cambiar_cita(uuid, date, time, int, text) to authenticated;

-- Limpieza: citas resueltas de más de 30 días.
select cron.schedule('kubel-onred-citas-limpiar', '45 3 * * *',
  $$delete from public.onred_citas where estado in ('hecho', 'descartado') and actualizado_en < now() - interval '30 days'$$);
