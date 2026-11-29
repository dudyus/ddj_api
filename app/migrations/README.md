# Migração de carteiras com fichas

Os scripts `versions/001_wallet_status_enums.sql` e `versions/002_wallet_session_fields.sql`
devem ser aplicados em ordem no PostgreSQL. Confirme backup e inspecione sessões abertas
duplicadas antes da etapa 002. O índice único falha sem alterar ou encerrar carteiras se
encontrar mais de uma sessão `ATIVA` ou `ENCERRANDO` para o mesmo usuário.

As carteiras existentes recebem `unidade_saldo = LEGADO_MONETARIO`; nenhum saldo ou
histórico é recalculado. Novas carteiras são gravadas como `FICHAS`. Não execute estes
scripts no banco de produção sem autorização explícita.

## 003 · estimativa no registro

Aplique `versions/003_estimativa_registro.sql` depois de 001 e 002, com o backend novo
ainda desligado. A migration cria somente uma coluna `JSON` anulável em cada tabela
`aposta`, `aposta_multipla` e `item_aposta_multipla`. Não há preenchimento retroativo,
conversão de unidades ou atualização de saldos. Exemplo para um PostgreSQL descartável,
já preparado com o esquema anterior e com a conexão selecionada pelas variáveis `PG*`:

```powershell
psql -X -v ON_ERROR_STOP=1 -f app/migrations/versions/003_estimativa_registro.sql
```

### Conteúdo de `estimativa_registro`

- `multiplicador`, `fichas_comprometidas` e `registrado_em` guardam o contexto original.
  O multiplicador registrado na múltipla é preservado se uma seleção for cancelada
  e o multiplicador vigente mudar. As fichas ficam na múltipla, sem rateio pelos itens.
- `probabilidade_estimada`, `modelo`, `versao_modelo`, `origem` e `estimado_em`
  ficam preenchidos quando a estimativa do modelo está disponível. As datas usam UTC.
- `valor_esperado_liquido` fica preenchido somente quando há probabilidade fundamentada
  para o resultado binário e um valor comprometido. `motivo_indisponibilidade` distingue
  registros manuais, seleções sem estimativa, partidas fora do contexto pré-jogo,
  histórico insuficiente, múltiplas sem probabilidade conjunta e itens sem fichas próprias.
- Os números decimais são armazenados como strings decimais. O objeto inteiro fica
  em SQL NULL nos registros antigos e em sessões monetárias legadas. A aplicação
  preenche a coluna na transação de criação e a ignora nas operações de liquidação,
  cancelamento e consulta. O histórico lê a estimativa previamente gravada.

### Premissas e cálculo

Para uma simulação binária com `f` fichas, multiplicador decimal `m` e probabilidade
estimada `p`, um ganho devolve `f × m` fichas, das quais `f` correspondem ao valor
comprometido. Uma perda tem resultado líquido `−f`. Assim:

```text
E[líquido] = p × f × (m − 1) + (1 − p) × (−f)
           = f × (p × m − 1)
```

Com 10 fichas e multiplicador 2,00, estimativas de 60%, 40% e 50% produzem,
respectivamente, +2,00, −2,00 e 0,00 fichas de valor esperado líquido. O retorno
bruto esperado seria `p × f × m`. A probabilidade é a do modelo, sem substituição
por probabilidade implícita ou por uma diferença entre probabilidades.

O cálculo usa `Decimal`, quatro casas para a probabilidade do modelo e os valores
efetivamente persistidos para fichas e multiplicador. O valor esperado por simulação
é arredondado a duas casas, com empates afastados de zero. As sessões somam os valores
já arredondados e os resultados líquidos efetivamente armazenados. A cobertura é
`quantidade comparável / quantidade liquidada com ganho ou perda`, a quatro casas.
Sem simulações liquidadas, a cobertura fica indisponível. Sem pares comparáveis,
observado e esperado do subconjunto ficam indisponíveis.

A versão 1 usa os placares visíveis na base durante o registro, com data anterior
ao registro e à partida analisada. Exige histórico completo em pelo menos um jogo
de cada equipe no mando relevante. A base registra a data da partida, sem carimbo
de ingestão por placar. A estimativa é heurística e sua disponibilidade não valida
sua calibração. Uma seleção individual pode ter probabilidade gravada em uma
múltipla, mas não existe estimativa conjunta implementada.

### Validação

No backend, execute `python -m unittest discover -s tests`. No frontend, execute
`npx tsc --noEmit --incremental false` e `npm run test:e2e`. O Playwright sobe a API
em 8001 com SQLite descartável e redireciona para ela as requisições do navegador.

Para validar pela interface com um backend apontado para um ambiente descartável:
crie uma carteira de fichas e registre uma simulação simples com a opção de vincular
partida. Escolha uma partida futura com histórico e um desfecho suportado. Registre
também uma simulação manual. Liquide ambas, encerre a sessão e abra os detalhes no
Histórico. A cobertura deve ser 50%, e observado, esperado e diferença devem se
referir apenas à simulação vinculada. O resultado líquido da sessão abrange a carteira inteira.

