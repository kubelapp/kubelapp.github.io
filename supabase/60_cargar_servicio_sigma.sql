-- 60 — Carga manual de un servicio SIGMA por su número (oficina · Inicio).
-- La oficina escribe el nº en Inicio; esto lanza sigma-sync con ?cargar=<nº> (fire-and-forget, como comprobar_tasho).
-- El robot lee la FICHA (no el listado), prueba VLL y luego PAL, y vuelca el servicio en partes.
-- Aparece en la lista por tiempo real en unos segundos. Sirve para los antiguos que ya no salen en "en curso".

-- Lanzador (pg_net → Edge Function con la cabecera secreta y ?cargar=<nº>)
create or replace function privado.lanzar_sigma_cargar(p_num text) returns bigint
language plpgsql security definer set search_path to 'public','privado','extensions' as $$
declare s text; i bigint;
begin
  select valor into s from privado.ajustes where clave = 'notif_secreto';
  select net.http_post(
    url := 'https://hytmotuhdxbzpustnlzx.supabase.co/functions/v1/sigma-sync',
    params := jsonb_build_object('cargar', p_num),
    body := '{}'::jsonb,
    headers := jsonb_build_object('Content-Type', 'application/json', 'x-kubel-secreto', s),
    timeout_milliseconds := 150000) into i;
  return i;
end $$;
revoke all on function privado.lanzar_sigma_cargar(text) from public, anon, authenticated;

-- RPC desde la oficina: comprueba el rol, normaliza el número y lanza el robot
create or replace function public.cargar_servicio_sigma(p_num text) returns void
language plpgsql security definer set search_path to 'public','privado' as $$
begin
  if not exists (select 1 from public.perfiles p where p.id = auth.uid() and p.rol in ('oficina','admin')) then
    raise exception 'Solo la oficina puede cargar servicios';
  end if;
  p_num := regexp_replace(coalesce(p_num, ''), '\D', '', 'g');
  if p_num !~ '^\d{3,}$' then raise exception 'Número de servicio no válido'; end if;
  perform privado.lanzar_sigma_cargar(p_num);
end $$;
revoke all on function public.cargar_servicio_sigma(text) from public, anon;
grant execute on function public.cargar_servicio_sigma(text) to authenticated;
