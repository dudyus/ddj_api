# Dono do Jogo · API

API de uma plataforma educativa de simulação esportiva com fichas virtuais,
sem valor monetário. O objetivo é estudar probabilidade, incerteza e decisões
de risco. O histórico das sessões distingue resultados observados, expectativas
estatísticas e comportamentos registrados.

## Arquitetura e dependências

- Python 3.12 ou 3.13, FastAPI e Uvicorn na camada HTTP.
- SQLAlchemy e psycopg2 no acesso ao PostgreSQL. SQLite descartável nos testes.
- JWT e bcrypt na autenticação. A API autoriza operações por proprietário.
- Next.js e React no frontend. A API expõe partidas, perfil, carteira e histórico.
- A importação de calendário e placares consulta a Football-Data.org. As telas
  de estudo usam partidas e placares já persistidos no banco.

## Configuração no Windows (PowerShell)

Na pasta deste README, prepare o ambiente Python e o arquivo `.env` local.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Use valores do seu ambiente para as variáveis abaixo. Os exemplos são fictícios.

```dotenv
DATABASE_URL=postgresql://USUARIO:SENHA@HOST:5432/BANCO
JWT_SECRET=SUBSTITUA_POR_UM_SEGREDO_ALEATORIO
ALLOWED_ORIGINS=http://localhost:3000
FOOTBALL_DATA_API_KEY=
ODDS_API_MOCK=true
ODDS_API_KEY=
```

`FOOTBALL_DATA_API_KEY` é usada na atualização de partidas. O catálogo legado
de multiplicadores marca cada item como `SIMULADA` ou `FONTE_EXTERNA` e fica
fora das telas de análise. A importação que grava dados é uma operação local
de manutenção, executada em um banco autorizado e com backup:

```powershell
.\.venv\Scripts\python.exe -c "from app.services.importar_partidas_service import importar_partidas; print(importar_partidas())"
```

### Banco de dados e testes

As migrations versionadas pressupõem um esquema inicial existente, com
as tabelas do projeto. O ambiente acadêmico já usa o PostgreSQL com 001, 002
e 003. Para outro ambiente, consulte [migrations](app/migrations/README.md):
001 prepara enums, 002 adiciona campos e índice de sessão, e 003 acrescenta
estimativas históricas anuláveis. As migrations não são disparadas no startup.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

A suíte do backend cria bancos em memória. O Playwright inicia outro backend
em 8001 com SQLite temporário, partidas fictícias e chave JWT descartável.
O frontend inicia ou reutiliza o serviço local em 3000.

### Modelo estatístico e comparação

O modelo heurístico usa médias de gols marcados e sofridos no mando relevante.
Combina ataque e defesa adversária para estimar gols, aplica uma regra
heurística aos desfechos e uma curva logística ao total de gols. Lesões,
escalações e mudanças recentes de desempenho ficam fora do cálculo. Com pouco
histórico, a análise da partida usa referências. A captura de valor esperado
exige amostra para os dois mandos e dados anteriores ao registro.

Para fichas `f`, probabilidade registrada `p` e multiplicador `m`, o valor
esperado líquido é `f × (p × m − 1)`. O ganho líquido é `f × (m − 1)` e a
perda líquida é `−f`. O cálculo é decimal e arredondado a duas casas, com
empates afastados de zero. Múltiplas sem probabilidade conjunta, seleções
manuais sem estimativa e registros antigos têm expectativa indisponível.
A comparação agrega observado e esperado no mesmo subconjunto liquidado.
Cobertura = simulações comparáveis ÷ simulações liquidadas com ganho ou
perda. Cancelamentos e pendências ficam fora. Uma amostra pequena não
valida a calibração nem prevê resultados individuais.

### Segurança e publicação

Mantenha o serviço de demonstração restrito a loopback. Proteja o `.env`,
chaves, logs, backups e capturas com informações pessoais. Guarde backups
fora de diretórios compartilhados e revise o índice do Git antes de publicar.
Antes de exposição pública, revise alertas de dependências, use HTTPS e
defina validade e revogação de sessão. O projeto mantém o JWT no armazenamento do
navegador e ainda aceita senhas antigas em texto puro para atualização
progressiva ao autenticar. Planeje a remoção desse caminho legado com o
responsável pelos dados antes de uma publicação pública.

# Indicadores retrospectivos da carteira de fichas

A análise é feita no histórico de sessões encerradas, usando as movimentações reais
em `historico_banca`. Não é uma avaliação clínica. A chave de cada simulação é o
par tipo e identificador. Uma múltipla conta uma vez, pelo registro da carteira
referente ao conjunto, e seus itens não são contados separadamente.

| Indicador | Critério | Exemplo fictício |
| --- | --- | --- |
| Aumentos após perdas | Em cada nova entrada, comparar as fichas com as da última perda já confirmada na mesma sessão. Contar se o valor for estritamente maior. Uma perda nova substitui a referência. Um ganho ou cancelamento não a substitui. | Uma perda de 10 foi confirmada às 14h. Entradas de 20 às 13h59, de 15 às 14h01 e de 10 às 14h02 produzem uma ocorrência. |
| Exposição individual | Dividir o valor comprometido pelo saldo disponível imediatamente anterior ao débito. Esse saldo é a soma do saldo pós-entrada e do valor debitado, registrados na mesma movimentação. Mostrar o máximo e a média aritmética das proporções. | Entradas de 20 com saldo prévio de 100 e de 30 com saldo prévio de 60 dão 20% e 50%. O máximo é 50% e a média é 35%. |
| Sequência de perdas | Ordenar as liquidações por horário, contar perdas consecutivas e reiniciar a contagem em um ganho. Cancelamentos não contam e não interrompem a sequência. | Perda, cancelamento, perda, ganho, perda dão sequência máxima de duas. |
| Exposição simultânea | Somar valores na entrada e retirar o compromisso original na liquidação ou no cancelamento. Mostrar o maior total pendente. | Uma entrada de 20 e outra de 15 antes da primeira liquidação dão pico de 35 fichas. |

A exposição individual, a simultânea e os aumentos incluem entradas efetivamente
debitadas mesmo quando a simulação é cancelada depois. O cancelamento libera
a exposição simultânea. Os percentuais são descritivos e a API armazena a
proporção com quatro casas decimais na resposta.

Indicadores que dependem de ordem ficam indisponíveis quando faltam movimentações,
há vínculo inconsistente, duplicidade, horários necessários ausentes ou empate
que impede ordenar os eventos usados no indicador. A exposição individual independe
do horário, mas exige um débito e saldo pós-entrada válidos para cada simulação.
Sessões de fichas antigas com dados suficientes usam os registros originais.
Sessões monetárias legadas ficam fora da análise. Nenhum horário é imputado.

As observações são textos fixos acionados pelas ocorrências e pela disponibilidade
dos indicadores. Elas explicam risco, incerteza e respeito aos limites da sessão.
Nenhuma migration adicional é necessária para estes indicadores.
