# SDFS — Sistema Distribuído de Armazenamento e Sincronização de Arquivos

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependências](https://img.shields.io/badge/depend%C3%AAncias-nenhuma%20(stdlib)-brightgreen)

Trabalho final da disciplina de **Sistemas Distribuídos** — Universidade Federal de Uberlândia
(UFU), Faculdade de Computação (FACOM). Professor: Dr. Diego Nunes Molinos.

**Equipe:** Arthur Martins Aguiar,Angelo Toshio Kaminise Alves, Caio Canêdo Borges, Luiz Fellipe Silva Lima,
Nicolas Nery Castro Silva e Thales Cavalheiro de Oliveira da Luz.

Um sistema simplificado de
armazenamento e sincronização de arquivos entre clientes e servidor, com foco em
**transferência confiável** e **integridade**.

Implementado em Python puro (somente biblioteca padrão: `socket`, `threading`,
`hashlib`, `json`), com protocolo próprio sobre TCP.

## Sumário

- [Requisitos atendidos](#requisitos-atendidos)
- [Arquitetura](#arquitetura)
- [Instalação](#instalação)
- [Uso rápido](#uso-rápido)
- [Demonstração](#demonstração)
- [Testes](#testes)
- [Docker](#docker)
- [Estrutura do repositório](#estrutura-do-repositório)
- [Documentação](#documentação)

## Requisitos atendidos

| Requisito do enunciado | Como foi implementado |
|---|---|
| Listagem, upload e download em um **diretório delimitado** | Comandos `ls`, `upload`, `download` (e `rm`). O servidor só opera dentro de `--root`; caminhos com `..`, absolutos ou que escapem por *symlink* são rejeitados (`sdfs/storage.py`). |
| **Transferência em blocos** pela rede | Protocolo próprio sobre TCP: cada bloco (64 KiB por padrão, configurável) vai em um *frame* com seu próprio SHA-256 (`sdfs/protocol.py`). |
| **Verificação de integridade por hash** após a transferência | SHA-256 por bloco **e** do arquivo inteiro. No upload o arquivo só é publicado (troca atômica) se o hash final conferir; no download o arquivo parcial só vira o arquivo final se o hash conferir. |
| **Sincronizar** alterações do servidor para **pelo menos dois clientes**, por solicitação ou verificação periódica | `sdfs sync DIR --once` (sob demanda) ou `sdfs sync DIR --interval N` (periódica). Sincronização bidirecional com detecção de conflitos, testada com 2 e 3 clientes (`sdfs/sync.py`). |
| Demonstração: interromper uma transferência | Falha detectada no servidor (log `FALHA DETECTADA`), parcial mantido e **retomada** automática no ponto em que parou — para upload e download. Opções `--fail-after-bytes` e `--corrupt-chunk` simulam falhas. |

## Arquitetura

```
             ┌───────────────────────── Servidor (sdfs server) ─────────────────────────┐
             │  ThreadingTCPServer (1 thread por conexão)                                │
             │  ├─ Storage: diretório delimitado + .sdfs/manifest.json (hash, versão,    │
             │  │           revisão global) + .sdfs/parts/ (uploads parciais)            │
             │  └─ Operações: HELLO, LIST, STAT, UPLOAD/CHUNK/COMMIT, DOWNLOAD, DELETE   │
             └───────────────▲──────────────────────▲──────────────────────▲─────────────┘
                     TCP     │ frames               │                      │
             ┌───────────────┴───────┐   ┌──────────┴────────────┐   ┌─────┴──────────────┐
             │ Cliente CLI           │   │ Cliente de sync A     │   │ Cliente de sync B  │
             │ ls/upload/download/rm │   │ verificação periódica │   │ verificação ...    │
             └───────────────────────┘   └───────────────────────┘   └────────────────────┘
```

* **Frame**: `[4 bytes: tamanho do cabeçalho][cabeçalho JSON][payload binário]`.
* **Upload**: `UPLOAD` (tamanho + SHA-256) → servidor responde o *offset* de onde continuar
  (0 ou o tamanho do parcial existente) → `CHUNK`s com SHA-256 de cada bloco, cada um confirmado
  (*ack*) ou recusado (`chunk_hash_mismatch` → retransmissão) → `COMMIT` → verificação do hash
  completo → `os.replace` atômico.
* **Download**: `DOWNLOAD(offset)` → servidor envia blocos com SHA-256 → cliente grava em
  `.<nome>.sdfs-part`; bloco inválido ⇒ reconecta e continua do último bloco bom; queda ⇒ parcial
  fica para a próxima tentativa; ao final, confere o SHA-256 total.
* **Sincronização**: compara, para cada arquivo, o hash local, o hash no servidor e o hash da
  última sincronização (base) — algoritmo de três vias. Detalhes em [`docs/arquitetura.md`](docs/arquitetura.md).

## Instalação

Requer Python 3.10+. Não há dependências de execução.

```bash
git clone <url-deste-repositorio>
cd <pasta>
python -m pip install -e ".[dev]"     # instala o comando `sdfs` e o pytest
```

Sem instalar, tudo funciona também com `python -m sdfs ...` a partir da raiz do repositório.

## Uso rápido

```bash
# Terminal 1 — servidor
sdfs server --root ./server-data --port 9000

# Terminal 2 — cliente
sdfs gen exemplo.bin 20M                     # gera um arquivo aleatório de 20 MiB
sdfs upload exemplo.bin -r pasta/exemplo.bin
sdfs ls
sdfs download pasta/exemplo.bin -o copia.bin # mostra os dois SHA-256 e [OK]
sdfs rm pasta/exemplo.bin

# Sincronização entre dois clientes (dois terminais)
sdfs sync ./cliente-a --interval 2 --client-id A
sdfs sync ./cliente-b --interval 2 --client-id B
# ou sob demanda:
sdfs sync ./cliente-a --once
```

Opções de rede comuns: `--host` (ou `SDFS_HOST`), `--port` (ou `SDFS_PORT`), `--chunk-size 256K`.

### Simulação de falhas

| Opção | Efeito |
|---|---|
| `--fail-after-bytes N` (cliente) | Derruba a conexão após N bytes de dados (upload ou download). Rodar o mesmo comando de novo **retoma** a transferência. |
| `--corrupt-chunk I` (cliente) | Corrompe o bloco I do upload uma vez; o servidor detecta pelo hash e pede retransmissão. |
| `--corrupt-download-chunk I` (servidor) | Corrompe o bloco I do próximo download; o cliente detecta e retoma do último bloco válido. |

Também é possível interromper "de verdade" com `Ctrl+C` no meio de um upload/download grande — o
comportamento é o mesmo.

## Demonstração

O roteiro da apresentação está automatizado:

```bash
python scripts/demo.py           # executa tudo
python scripts/demo.py --pause   # pausa entre as etapas (para apresentar)
```

Ele sobe um servidor e clientes em processos separados e mostra:

1. **Arquivos de tamanhos diferentes** (0 B, 1 KiB, 1 MiB, 30 MiB): upload, listagem, download e
   comparação dos SHA-256.
2. **Alteração em um cliente refletida no outro**: dois clientes `sync` periódicos; um cria e
   edita `relatorio.txt`, o outro recebe; depois o caminho inverso.
3. **Interrupção**: upload cortado em 40% → servidor registra `FALHA DETECTADA`, o arquivo
   incompleto não aparece na listagem → repetição retoma de onde parou e o hash confere. O mesmo
   para download, e um bloco corrompido sendo retransmitido.

Os logs ficam em `demo-run/`. Um guia passo a passo para fazer a demonstração manualmente está em
[`docs/demonstracao.md`](docs/demonstracao.md).

## Testes

```bash
python -m pytest -v
```

45 testes automatizados (rodam em ~7 s), executados também no GitHub Actions em Python
3.10–3.13 (Linux) e macOS:

| Arquivo | O que cobre |
|---|---|
| `tests/test_protocol.py` | Framing, frames truncados, cabeçalho inválido/grande demais |
| `tests/test_storage.py` | Diretório delimitado (`..`, caminho absoluto, *symlink*), detecção de alterações, versão |
| `tests/test_transfer.py` | 8 tamanhos (0 B a 3 MiB, nas bordas do bloco), hash, retransmissão de bloco corrompido (upload e download), arquivo com hash errado rejeitado, **retomada** de upload e download, arquivo alterado entre tentativas, 8 clientes concorrentes |
| `tests/test_sync.py` | Propagação entre 2 e 3 clientes, edição nos dois sentidos, remoção, alteração feita no servidor, **conflito**, sincronização periódica em segundo plano |
| `tests/test_cli.py` | Ponta a ponta com processos reais: falha + retomada pela linha de comando |

Desempenho (`python scripts/benchmark.py`, localhost) — ver [`docs/relatorio.md`](docs/relatorio.md).

## Docker

```bash
docker compose up --build
# coloque/edite arquivos em ./volumes/cliente-a e veja-os aparecer em ./volumes/cliente-b
```

## Estrutura do repositório

```
sdfs/
  protocol.py   framing TCP (cabeçalho JSON + payload binário)
  hashing.py    SHA-256 de bytes e arquivos
  storage.py    diretório delimitado, manifesto, uploads parciais, commit atômico
  server.py     servidor multi-thread e injeção de falhas
  client.py     cliente: list/stat/upload/download/delete, retomada e retransmissão
  sync.py       sincronização bidirecional (três vias) periódica ou sob demanda
  cli.py        linha de comando (`sdfs ...`)
tests/          testes automatizados (pytest)
scripts/        demo.py (roteiro da apresentação), benchmark.py
docs/           arquitetura, protocolo, roteiro de demonstração, relatório técnico
```

## Documentação

* [`docs/arquitetura.md`](docs/arquitetura.md) — componentes, algoritmo de sincronização, decisões de projeto
* [`docs/protocolo.md`](docs/protocolo.md) — especificação das mensagens
* [`docs/demonstracao.md`](docs/demonstracao.md) — roteiro da demonstração
* [`docs/relatorio.md`](docs/relatorio.md) — relatório técnico

## Limitações conhecidas

* Sem autenticação nem criptografia (TLS) — fora do escopo do trabalho.
* Servidor único (sem replicação); o foco é a relação cliente–servidor.
* Sincronização por *polling*; não há *push* do servidor.
* Arquivos são reenviados inteiros quando mudam (sem *delta sync*).
