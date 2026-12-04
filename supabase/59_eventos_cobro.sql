-- Cobro de eventos SIGMA
-- Al subir una factura de SIGMA con bloque de eventos (S02 «Ajuste liquidación
-- individual», S08 «Abono de pago de urgencias»…), el admin coteja cada línea por
-- su Rep (= servicio) contra la tabla de Eventos SIGMA y, al aplicar, marca el
-- evento como cobrado con su importe y el nº de factura. Solo lectura/escritura
-- de admin (la política «eventos solo admin» ya cubre estas columnas).
alter table public.eventos_sigma
  add column if not exists cobrado_en  timestamptz,
  add column if not exists importe     numeric(10,2),
  add column if not exists factura_ref text;
