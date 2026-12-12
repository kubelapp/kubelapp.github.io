-- KUBEL — SQL 61 (12/12/2026): Repasos ONRED — notas internas y marca de "repasado".
-- La oficina tiene una vista de lectura rápida de las listas de ONRED (su portal es muy lento).
-- Esta tabla guarda SOLO lo propio de la oficina por número de servicio onRed:
--   una nota interna y cuándo/quién lo repasó. No va a ONRED. Es independiente del lector
--   (el lector escribe onred_servicios y no toca esto).
create table if not exists public.onred_repaso (
  numero          text primary key,
  nota            text not null default '',
  repasado_en     timestamptz,
  repasado_por    text,
  actualizado_en  timestamptz not null default now()
);

alter table public.onred_repaso enable row level security;
drop policy if exists "oficina gestiona repasos onred" on public.onred_repaso;
create policy "oficina gestiona repasos onred" on public.onred_repaso
  for all to authenticated using (es_oficina()) with check (es_oficina());

-- Opcional (tiempo real entre ordenadores de la oficina). La web también refresca
-- la vista con el evento de onred_lecturas, así que no es imprescindible:
-- alter publication supabase_realtime add table public.onred_repaso;
