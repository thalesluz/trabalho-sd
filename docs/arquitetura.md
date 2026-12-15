# Arquitetura

## Componentes

| Módulo | Responsabilidade |
|---|---|
| `protocol.py` | Delimitação de mensagens sobre o *stream* TCP (cabeçalho JSON + payload binário). |
| `storage.py` | Diretório delimitado do servidor. Valida caminhos, mantém o manifesto (`.sdfs/manifest.json`) com tamanho, SHA-256, versão de cada arquivo e uma revisão global; guarda uploads parciais em `.sdfs/parts/`; publica uploads com `os.replace` (atômico). |
| `server.py` | `ThreadingTCPServer`: uma thread por conexão. Implementa as operações e registra falhas detectadas. |
| `client.py` | Operações do cliente, transferência em blocos com verificação, retransmissão e retomada. |
| `sync.py` | Sincronização bidirecional de um diretório local, periódica ou sob demanda. |
| `cli.py` | Linha de comando. |

## Transferência confiável

O TCP já garante entrega ordenada, mas não protege contra (a) quedas de conexão no meio de
um arquivo, (b) corrupção fora da camada de transporte (disco, memória, *bugs*), nem
(c) arquivos alterados durante a cópia. O sistema trata cada caso:

| Falha | Detecção | Reação |
|---|---|---|
| Queda de conexão no upload | servidor recebe EOF no meio de um frame | registra `FALHA DETECTADA`, mantém o parcial (só blocos verificados); arquivo **não** é publicado; nova tentativa retoma do offset |
| Queda no download | cliente recebe EOF/erro | mantém `.<nome>.sdfs-part` + metadados (hash esperado); nova tentativa retoma |
| Bloco corrompido (upload) | SHA-256 do bloco não confere no servidor | `chunk_hash_mismatch` → cliente retransmite (até 3 vezes) |
| Bloco corrompido (download) | SHA-256 do bloco não confere no cliente | reconecta e continua do último bloco válido (até 3 vezes) |
| Arquivo final diferente do declarado | SHA-256 total no `COMMIT` / fim do download | descarta o parcial, erro `hash_mismatch` |
| Arquivo mudou no servidor entre tentativas | hash do servidor ≠ hash salvo com o parcial | descarta o parcial e recomeça |

**Atomicidade**: leitores nunca veem um arquivo pela metade — no servidor o arquivo só é
movido para o diretório público após a verificação; no cliente o `.sdfs-part` só substitui o
destino após a verificação.

**Consistência do download**: o servidor abre o arquivo sob *lock* junto com a leitura do
manifesto; como as escritas usam `os.replace`, o descritor aberto continua apontando para o
conteúdo cujo hash foi anunciado, mesmo se outro cliente substituir o arquivo durante o envio.

## Sincronização

Cada cliente guarda em `.sdfs-sync/state.json` o hash de cada arquivo na última
sincronização bem-sucedida (*base*). A cada ciclo:

1. `LIST` no servidor → hash remoto `R` de cada arquivo.
2. Varredura local → hash local `L` (com *cache* por tamanho + mtime, para não recalcular).
3. Para cada caminho, comparação de três vias com a base `B`:

| L vs B | R vs B | Ação |
|---|---|---|
| igual | igual | nada |
| mudou | igual | upload (ou `DELETE` se L sumiu) |
| igual | mudou | download (ou remove local se R sumiu) |
| mudou | mudou, L = R | apenas atualiza a base |
| mudou | mudou, L ≠ R | **conflito**: versão do servidor prevalece; a local é renomeada para `nome (conflito <cliente> <data>).ext` e enviada no ciclo seguinte — nenhuma edição é perdida |

Uploads e remoções feitos pela sincronização enviam `base_sha256 = R`. Se outro cliente
alterou o arquivo no intervalo entre o `LIST` e o `COMMIT`, o servidor responde `conflict` e
a situação é resolvida no próximo ciclo pela regra acima (concorrência otimista).

**Periódica × sob demanda**: `sdfs sync DIR --interval N` repete o ciclo a cada N segundos
(*polling*); `sdfs sync DIR --once` executa um ciclo e sai. Alterações feitas diretamente no
diretório do servidor também são detectadas (o manifesto é atualizado a cada `LIST`).

## Concorrência no servidor

* Uma thread por conexão (`ThreadingTCPServer`).
* Um `RLock` protege o manifesto e as operações de publicação/remoção.
* Dois uploads simultâneos do mesmo conteúdo para o mesmo caminho seriam gravados no mesmo
  parcial; o segundo recebe `busy`.

## Decisões de projeto

* **Somente biblioteca padrão** — facilita reprodução (nenhuma dependência para executar).
* **JSON no cabeçalho + payload binário** — legível para depuração, sem custo de codificar os
  dados (sem base64).
* **ACK por bloco no upload** — permite retransmitir só o bloco ruim e saber exatamente até onde
  o servidor tem dados válidos. O custo de latência é pequeno com blocos de 64 KiB ou mais
  (ver benchmark no relatório).
* **SHA-256** — padrão, disponível no `hashlib`, resistente a colisões.
* **Polling com revisão global** — simples e robusto; o servidor não precisa manter conexões
  abertas com os clientes.
