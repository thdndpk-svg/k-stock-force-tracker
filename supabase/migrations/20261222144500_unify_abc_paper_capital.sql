create table abc_push.paper_capital(
 effective date primary key,
 amount bigint not null check(amount between 1 and 10000000000)
);
alter table abc_push.paper_capital enable row level security;
insert into abc_push.paper_capital(effective,amount) values ('2026-12-23',10000000);
