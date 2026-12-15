# Protocolo SDFS (versão 1)

Transporte: TCP. Uma conexão pode executar várias operações em sequência.

## Frame

```
+---------------------+---------------------------+------------------------+
| uint32 big-endian   | cabeçalho JSON (UTF-8)    | payload (payload_len   |
| = tamanho do JSON   | inclui "payload_len"      | bytes, pode ser vazio) |
+---------------------+---------------------------+------------------------+
```

Limites: cabeçalho ≤ 1 MiB, payload ≤ 8 MiB. Frames fora do formato encerram a conexão.

Respostas têm `"ok": true` ou `"ok": false` com `"error"` (código) e `"message"`.

| Código de erro | Significado |
|---|---|
| `invalid_path` | caminho fora do diretório delimitado / inválido |
| `not_found` | arquivo inexistente |
| `conflict` | versão no servidor difere da `base_sha256` informada |
| `hash_mismatch` | SHA-256/tamanho final não confere; upload descartado |
| `chunk_hash_mismatch` | bloco chegou corrompido; reenviar o mesmo offset |
| `bad_offset`, `bad_request`, `busy` | erros de uso do protocolo |

## Operações

### HELLO
```json
→ {"op": "HELLO", "protocol": 1}
← {"ok": true, "server": "sdfs", "protocol": 1}
```

### LIST
```json
→ {"op": "LIST"}
← {"ok": true, "revision": 12,
   "files": [{"path": "docs/a.txt", "size": 10, "sha256": "…", "mtime": 1734300000.0, "version": 3}]}
```
`revision` aumenta a cada alteração no servidor (upload, remoção ou mudança feita diretamente
no diretório). `version` aumenta a cada alteração de um arquivo.

### STAT
```json
→ {"op": "STAT", "path": "docs/a.txt"}
← {"ok": true, "file": {…}}
```

### UPLOAD
```
→ {"op":"UPLOAD","path":"a.bin","size":N,"sha256":"<hash do arquivo>"[,"base_sha256":"…"|null]}
← {"ok":true,"offset":K}                      K = 0, ou bytes já recebidos (retomada)
repete enquanto K < N:
  → {"op":"CHUNK","offset":K,"sha256":"<hash do bloco>"} + bytes
  ← {"ok":true,"offset":K+len}                bloco verificado e gravado
  ← {"ok":false,"error":"chunk_hash_mismatch","offset":K}   reenviar o bloco
→ {"op":"COMMIT"}
← {"ok":true,"file":{…},"revision":R}         hash total conferido, publicado atomicamente
← {"ok":false,"error":"hash_mismatch"}        parcial descartado
```
* O parcial é identificado por `(path, sha256)`. Se a conexão cair, o servidor registra a falha
  e mantém o parcial; um novo `UPLOAD` do mesmo conteúdo recebe `offset = K` e continua.
* `base_sha256` (opcional) implementa concorrência otimista: o servidor só aceita se o hash
  atual do arquivo for esse (`null` = o arquivo não pode existir). Usado pela sincronização.
* Parciais abandonados há mais de 24 h são apagados quando o servidor inicia.

### DOWNLOAD
```
→ {"op":"DOWNLOAD","path":"a.bin","offset":K,"chunk_size":65536}
← {"ok":true,"file":{…},"offset":K}
← {"type":"chunk","offset":K,"sha256":"…"} + bytes      (vários)
← {"type":"end","offset":N}
```
O cliente verifica cada bloco. Se um bloco não confere, fecha a conexão e pede de novo a partir
do último offset válido. Se o SHA-256 informado em `file` mudou desde a tentativa anterior, o
parcial é descartado e o download recomeça do zero. O arquivo final só substitui o destino após
o SHA-256 completo conferir.

### DELETE
```json
→ {"op": "DELETE", "path": "a.bin"[, "base_sha256": "…"]}
← {"ok": true, "revision": 13}
```
