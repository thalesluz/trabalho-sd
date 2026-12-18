# Relatório Técnico — Sistema Distribuído de Armazenamento e Sincronização de Arquivos

**Universidade Federal de Uberlândia (UFU) — Faculdade de Computação (FACOM)**  
**Disciplina:** Sistemas Distribuídos  
**Professor:** Dr. Diego Nunes Molinos  
**Data da avaliação:** 15/12/2026

**Acadêmicos:**

* Arthur Martins Aguiar
* Caio Canêdo Borges
* Luiz Fellipe Silva Lima
* Nicolas Nery Castro Silva
* Thales Cavalheiro de Oliveira da Luz

## 1. Introdução

Sistemas de armazenamento e sincronização de arquivos (como Dropbox, Google Drive ou
Syncthing) precisam mover dados entre máquinas por redes sujeitas a falhas e manter várias
cópias de um mesmo arquivo coerentes. Este trabalho implementa uma versão simplificada desse
tipo de sistema — o **SDFS** — com foco em **transferência confiável** e **integridade dos
dados**.

### 1.1 Objetivos

* Listar, enviar (*upload*) e baixar (*download*) arquivos de um diretório delimitado no servidor.
* Transferir arquivos em blocos pela rede.
* Verificar a integridade com hash após a transferência.
* Sincronizar as alterações do servidor com pelo menos dois clientes, sob demanda ou por
  verificação periódica.
* Detectar interrupções de transferência e reagir a elas de forma definida (neste trabalho:
  detecção + retomada).

## 2. Fundamentação

* **Modelo cliente–servidor** sobre **TCP**: o TCP fornece um fluxo de bytes ordenado e com
  retransmissão, mas não delimita mensagens nem garante que um arquivo inteiro chegou — por
  isso é necessário um protocolo de aplicação com *framing* e confirmação.
* **Funções de hash criptográficas (SHA-256)**: resumo de 256 bits; qualquer alteração no
  conteúdo altera o hash com probabilidade esmagadora. O checksum do TCP (16 bits) é fraco e
  só cobre o trecho de rede.
* **Atomicidade via renomeação**: `rename`/`os.replace` dentro do mesmo sistema de arquivos é
  atômico; usado para nunca expor arquivos parciais.
* **Concorrência otimista**: a operação informa a versão que espera encontrar e é recusada se
  houve alteração concorrente (semelhante a *compare-and-swap*).
* **Sincronização de três vias**: comparar estado local, remoto e o último estado comum permite
  distinguir "quem mudou" e identificar conflitos.

## 3. Arquitetura

O sistema tem um servidor e N clientes. O servidor (`ThreadingTCPServer`) atende cada conexão
em uma thread e só opera dentro do diretório configurado (`--root`). Os metadados ficam em
`.sdfs/manifest.json` (tamanho, SHA-256, versão de cada arquivo e uma revisão global) e os
uploads em andamento em `.sdfs/parts/`.

Há dois tipos de cliente: o **cliente de linha de comando** (`ls`, `upload`, `download`, `rm`) e
o **cliente de sincronização** (`sync`), que mantém um diretório local espelhado.

_(Inserir aqui o diagrama do README ou uma versão gráfica.)_

## 4. Protocolo

Cada mensagem é um *frame* `[uint32 tamanho][cabeçalho JSON][payload binário]`. O cabeçalho
JSON traz a operação e parâmetros; o payload carrega os bytes do bloco. As operações são
`HELLO`, `LIST`, `STAT`, `UPLOAD`/`CHUNK`/`COMMIT`, `DOWNLOAD` e `DELETE` — especificação
completa em [`protocolo.md`](protocolo.md).

Fluxo de upload:

```
Cliente                                   Servidor
  | UPLOAD(path, size, sha256)  --------->  | procura parcial de (path, sha256)
  |  <---------------------------  offset K |
  | CHUNK(K, sha256_bloco)+dados -------->  | confere hash do bloco, grava
  |  <---------------------  ok, offset K+n |   (ou chunk_hash_mismatch → reenviar)
  |  ... até size ...                       |
  | COMMIT  ----------------------------->  | confere SHA-256 total, os.replace
  |  <------------------- ok, versão, rev.  |
```

## 5. Mecanismos de confiabilidade e integridade

| Falha | Detecção | Comportamento |
|---|---|---|
| Queda de conexão no upload | EOF no meio de um frame | servidor registra a falha, guarda só blocos verificados; não publica; próxima tentativa **retoma** |
| Queda no download | EOF/erro no cliente | parcial `.nome.sdfs-part` + hash esperado; próxima tentativa **retoma** |
| Bloco corrompido | SHA-256 por bloco | upload: retransmissão do bloco; download: reconexão a partir do último bloco válido (até 3 tentativas) |
| Arquivo final inconsistente | SHA-256 total | parcial descartado, erro `hash_mismatch` |
| Arquivo mudou entre tentativas | hash do servidor ≠ hash salvo | descarta parcial e recomeça |
| Caminho malicioso (`../`, absoluto, *symlink*) | validação + `resolve()` | erro `invalid_path` |

Arquivos incompletos nunca ficam visíveis: no servidor, o arquivo só entra no diretório público
após o `COMMIT` verificado; no cliente, o parcial só substitui o destino após a verificação.

## 6. Sincronização

Cada cliente guarda o hash de cada arquivo na última sincronização (base `B`). A cada ciclo
compara o hash local `L`, o remoto `R` e `B`:

* só `L` mudou → envia (ou remove no servidor);
* só `R` mudou → baixa (ou remove localmente);
* ambos mudaram para o mesmo conteúdo → nada;
* ambos mudaram de forma diferente → **conflito**: a versão do servidor prevalece e a local é
  preservada como `nome (conflito <cliente> <data>).ext`, que é enviada no ciclo seguinte.

Uploads/remoções da sincronização usam `base_sha256` (concorrência otimista). Os clientes
verificam o servidor periodicamente (`--interval`) ou sob demanda (`--once`). Alterações feitas
diretamente no diretório do servidor também são detectadas.

## 7. Implementação

* Linguagem: Python 3.10+, apenas biblioteca padrão (`socket`, `socketserver`, `threading`,
  `hashlib`, `json`, `os`).
* ~1.500 linhas de código em `sdfs/`, organizadas em módulos de protocolo, armazenamento,
  servidor, cliente, sincronização e CLI.
* Injeção de falhas embutida para demonstração e testes: `--fail-after-bytes`,
  `--corrupt-chunk` (cliente) e `--corrupt-download-chunk` (servidor).
* Reprodutibilidade: `pip install -e .`, `Dockerfile` e `docker-compose.yml` (servidor + 2
  clientes), CI no GitHub Actions.

## 8. Testes e resultados

### 8.1 Testes automatizados

45 testes (`pytest`), executados no CI em Python 3.10, 3.11, 3.12 e 3.13 (Linux) e macOS:

* protocolo: *framing*, frames truncados e inválidos;
* armazenamento: diretório delimitado, detecção de mudanças, versões;
* transferência: 8 tamanhos de 0 B a 3 MiB (incluindo as bordas do tamanho de bloco),
  retransmissão de bloco corrompido no upload e no download, rejeição de arquivo com hash
  errado, retomada de upload e de download, recomeço quando o arquivo mudou, 8 clientes
  concorrentes;
* sincronização: 2 e 3 clientes, edição nos dois sentidos, remoção, alteração direta no
  servidor, conflito, modo periódico;
* ponta a ponta com processos reais via linha de comando.

### 8.2 Demonstração

`scripts/demo.py` executa o roteiro pedido (tamanhos diferentes com hashes, alteração
propagada entre clientes, interrupção com detecção e retomada). Trecho do log do servidor
durante a interrupção:

```
WARNING sdfs.server: [127.0.0.1:41248] FALHA DETECTADA: upload de interrompido/grande.bin
        interrompido em 3342336/8388608 bytes (conexão encerrada após 13107 de 65536 bytes).
        Parcial mantido para retomada.
INFO    sdfs.server: [127.0.0.1:41270] retomando upload de interrompido/grande.bin a partir de 3342336/8388608 bytes
INFO    sdfs.server: [127.0.0.1:41270] upload concluído e verificado: interrompido/grande.bin v1 sha256=df46136fb7e3dbb3
```

Note que o offset retomado (3 342 336 = 51 × 65 536) é múltiplo do bloco: o bloco que estava
chegando quando a conexão caiu foi descartado, pois não pôde ser verificado.

### 8.3 Desempenho

`python scripts/benchmark.py` (localhost, inclui o cálculo de SHA-256 de cada bloco e do
arquivo inteiro). Resultados de uma execução de referência — **refaça na sua máquina** e
substitua:

| Arquivo | Bloco | Upload (MiB/s) | Download (MiB/s) | Hash OK |
|---:|---:|---:|---:|:---:|
| 1 MiB | 16 KiB | 91.8 | 128.3 | ✔ |
| 1 MiB | 64 KiB | 171.0 | 259.3 | ✔ |
| 10 MiB | 16 KiB | 112.7 | 144.4 | ✔ |
| 10 MiB | 64 KiB | 189.3 | 313.2 | ✔ |
| 10 MiB | 256 KiB | 202.4 | 375.4 | ✔ |
| 10 MiB | 1 MiB | 244.6 | 393.0 | ✔ |
| 50 MiB | 16 KiB | 113.0 | 137.1 | ✔ |
| 50 MiB | 64 KiB | 209.5 | 278.0 | ✔ |
| 50 MiB | 256 KiB | 227.0 | 350.6 | ✔ |
| 50 MiB | 1 MiB | 273.5 | 362.9 | ✔ |

Observações: blocos maiores aumentam a vazão porque reduzem o número de idas e voltas (o
upload espera a confirmação de cada bloco) e o custo fixo por frame. O download é mais rápido
porque o servidor envia os blocos em sequência, sem esperar confirmação. Em contrapartida,
blocos maiores significam mais dados retransmitidos quando um bloco é corrompido. 64 KiB é um
meio-termo razoável e é o padrão.

## 9. Limitações e trabalhos futuros

* Sem autenticação e sem criptografia (poderia usar `ssl.wrap_socket`/TLS).
* Servidor único: não há replicação nem tolerância a falha do servidor.
* Sincronização por *polling*; uma alternativa é notificação *push* (conexão persistente ou
  *long polling* usando a revisão global).
* Arquivo alterado é reenviado por inteiro; *delta sync* (como o algoritmo do rsync) reduziria
  o tráfego.
* Upload com confirmação bloco a bloco (*stop-and-wait*); uma janela deslizante aumentaria a
  vazão em redes com latência alta.

## 10. Conclusão

Este trabalho apresentou o SDFS, um sistema de armazenamento e sincronização de arquivos em Python, usando apenas a biblioteca padrão. Todos os requisitos foram atendidos: listagem, upload e download em diretório delimitado, transferência em blocos sobre TCP, verificação de integridade com SHA-256 e sincronização entre dois ou mais clientes, sob demanda ou periódica.

O desenvolvimento mostrou que a confiabilidade do TCP não basta para garantir uma transferência correta de ponta a ponta. Por isso, combinamos hash por bloco, retomada a partir do último bloco válido e publicação atômica dos arquivos. Na sincronização, o algoritmo de três vias e o controle de concorrência otimista trataram edições simultâneas sem perda de dados. Assim, o trabalho exercitou conceitos centrais de Sistemas Distribuídos, como falhas parciais, consistência, concorrência e atomicidade.

A solução foi validada por 45 testes automatizados em integração contínua e por uma demonstração reproduzível. Como trabalhos futuros, destacam-se autenticação e criptografia (TLS), replicação do servidor e sincronização incremental.

## Referências

* TANENBAUM, A. S.; VAN STEEN, M. *Sistemas Distribuídos: princípios e paradigmas*. 2. ed. Pearson, 2007.
* COULOURIS, G. et al. *Sistemas Distribuídos: conceitos e projeto*. 5. ed. Bookman, 2013.
* NIST. *FIPS 180-4: Secure Hash Standard (SHS)*. 2015.
* POSTEL, J. *RFC 793: Transmission Control Protocol*. 1981.
* TRIDGELL, A.; MACKERRAS, P. *The rsync algorithm*. ANU, 1996.
* Documentação do Python: `socket`, `socketserver`, `hashlib`.
