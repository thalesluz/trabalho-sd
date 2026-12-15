# Roteiro de demonstração

Forma mais rápida: `python scripts/demo.py --pause` (faz tudo abaixo automaticamente e pausa
entre as etapas). Para fazer manualmente, use 4 terminais na raiz do repositório.

## Preparação

```bash
# T1 — servidor (deixe visível: os logs mostram as falhas detectadas)
python -m sdfs server --root ./demo/servidor

# T2 — cliente "avulso"
mkdir -p demo/c1 && cd demo/c1
python -m sdfs gen pequeno.bin 1K
python -m sdfs gen medio.bin 5M
python -m sdfs gen grande.bin 200M
```

## 1. Arquivos de tamanhos diferentes + hashes

```bash
python -m sdfs upload pequeno.bin medio.bin grande.bin -r arquivos
python -m sdfs ls
python -m sdfs download arquivos/grande.bin -o grande-baixado.bin
python -m sdfs hash grande.bin grande-baixado.bin      # hashes iguais
```

Cada comando de upload/download já imprime os dois SHA-256 e `[OK]`.

## 2. Alterar em um cliente e ver no outro

```bash
# T3
python -m sdfs sync ./demo/A --interval 2 --client-id A
# T4
python -m sdfs sync ./demo/B --interval 2 --client-id B
```

* Crie/edite `demo/A/notas.txt` num editor → em até 2 s aparece em `demo/B/notas.txt`.
* Edite em B → aparece em A.
* Apague em A → some em B.
* (Opcional) conflito: pare os dois, edite o mesmo arquivo nos dois, rode `sync --once` em A e
  depois em B: B fica com a versão de A e uma cópia `notas (conflito B ...).txt`.
* (Opcional) altere um arquivo direto em `demo/servidor/` → os dois clientes recebem.

## 3. Interromper uma transferência

**Opção A – queda real**: comece `python -m sdfs upload grande.bin -r teste/grande.bin` e
aperte `Ctrl+C` no meio (ou mate o processo).

**Opção B – queda simulada (reprodutível)**:

```bash
python -m sdfs upload grande.bin -r teste/grande.bin --fail-after-bytes 80M
```

O que mostrar:

1. Log do servidor (T1): `FALHA DETECTADA: upload de teste/grande.bin interrompido em X/Y bytes … Parcial mantido para retomada.`
2. `python -m sdfs ls` → `teste/grande.bin` **não** aparece (arquivo incompleto nunca é publicado).
3. Rode o mesmo upload de novo → `retomado de 80.0 MiB` e `sha256 … [OK]`.

Download, da mesma forma:

```bash
python -m sdfs download teste/grande.bin -o copia.bin --fail-after-bytes 50M
python -m sdfs download teste/grande.bin -o copia.bin     # retoma
```

Bloco corrompido:

```bash
python -m sdfs upload medio.bin -r x/medio.bin --corrupt-chunk 2
# servidor: "bloco corrompido ... pedindo retransmissão"; cliente: "1 bloco(s) retransmitido(s)"
```

## Perguntas prováveis na arguição

* *Por que verificar hash se o TCP já tem checksum?* O checksum do TCP é de 16 bits e só cobre o
  trecho de rede; não detecta corrupção em disco/memória nem arquivos alterados durante a cópia,
  e não ajuda quando a conexão cai.
* *Como sabe de onde retomar?* Upload: o servidor guarda apenas blocos já verificados e informa
  o offset no `UPLOAD`. Download: o tamanho do parcial local, desde que o hash esperado salvo
  com ele ainda seja o do servidor.
* *O que acontece se dois clientes editam o mesmo arquivo?* Concorrência otimista com
  `base_sha256`; o segundo detecta conflito e preserva a versão local como cópia.
* *Por que polling?* Simplicidade e tolerância a falhas: o servidor não guarda estado dos
  clientes; a revisão global torna a consulta barata.
