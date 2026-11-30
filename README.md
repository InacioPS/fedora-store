# Fedora Store

Loja gráfica para explorar aplicativos e pacotes Fedora, com foco em transparência de origem e compatibilidade com sessões de window manager.

## Prévia

![Catálogo da Fedora Store](preview/Screenshot%20from%202026-11-08%2000-11-28.png)

![Configurações da Fedora Store](preview/Screenshot%20from%202026-11-08%2000-28-00.png)

## Ambiente de desenvolvimento

Requer Nix com flakes e direnv. Na primeira utilização:

```sh
direnv allow
```

Ou entre no shell manualmente:

```sh
nix develop
```

## Executar

```sh
python -m fedora_store
```

A interface usa GTK4, libadwaita, ícones do tema instalado e o esquema de cores do sistema. O ícone de aplicativos no canto superior esquerdo permite escolher e salvar o estilo de navegação **Topnav** ou **Sidebar lateral**. Em **Configurações**, o usuário escolhe fontes de terceiros; uma definição Terra já existente é apenas habilitada, sem sobrescrever o arquivo do repositório. Ao abrir e antes de aplicar atualizações, verifica os metadados com `dnf --refresh` em segundo plano; se a verificação falhar, mostra os dados cacheados do DNF. O aplicativo se recusa a iniciar como administrador (`root`). Antes de cada alteração, um diálogo de revisão mostra as operações e as origens dos pacotes; nas operações via DNF ele também apresenta o plano proposto (`--assumeno`). Pacotes Flatpak e o RPM local são itens únicos e usam sua própria confirmação, sem prévia de transação DNF. A execução real solicita autorização do sistema por Polkit.

Em **Configurações → Execução em segundo plano**, **Manter na bandeja** mantém o processo ativo ao fechar a janela e expõe o ícone do aplicativo na bandeja compatível com StatusNotifierItem. **Iniciar ao entrar na sessão** cria `~/.config/autostart/fedora-store.desktop`, inicia oculto na bandeja e envia uma notificação quando houver atualizações. Desativar a bandeja também desativa a inicialização em segundo plano.

Em **RPM local**, arraste ou escolha um arquivo `.rpm` para revisar nome, versão, arquitetura, tamanho e resumo antes da instalação. O diálogo de revisão destaca que o arquivo é uma fonte local e que o DNF pode propor inclusões ou remoções adicionais. A instalação usa `pkexec dnf install -y /caminho/absoluto/do-pacote.rpm`; o DNF resolve dependências e o Polkit solicita autorização.

## Testes

```sh
python -m unittest discover -s tests
```

Os testes simulam leituras do DNF e operações privilegiais para verificar se o estado exibido (instalado, removido, atualizado ou cancelado) acompanha a operação sem reiniciar o aplicativo.

## Suporte e smoke

- [Suporte e troubleshooting](docs/SUPPORT.md): matriz de suporte, erros comuns e comportamento esperado.
- [Roteiro de smoke manual](docs/SMOKE_TEST.md): validação rápida (< 15 min) de catálogo, DNF, atualizações, COPR, Flatpak e RPM local.

## Qualidade e CI

O workflow `.github/workflows/ci.yml` roda em pushes para `main`, `developer` e `master`, em pull requests e manualmente. Em um container Fedora, ele executa:

```sh
ruff check .
python3 -m compileall -q fedora_store tests
desktop-file-validate packaging/io.github.fedorastore.FedoraStore.desktop
xvfb-run -a python3 -m unittest discover -s tests -v
```

O `xvfb-run` fornece um display virtual para os testes GTK4/libadwaita.

## Construir RPM

O primeiro pacote pode ser construído dentro do shell Nix:

```sh
nix develop
./packaging/build-rpm.sh
```

O artefato aparece em `.rpmbuild/RPMS/noarch/fedora-store-0.1.3-1.noarch.rpm`. O script cria um arquivo fonte limpo, força os caminhos Fedora (`/usr`) mesmo quando o `rpmbuild` vem do Nix e valida o arquivo `.desktop`.

## Bump de versão

Para manter `pyproject.toml`, `fedora_store/app.py`, `README.md` e `packaging/fedora-store.spec` sincronizados:

```sh
./packaging/bump-version.sh 0.1.4 "Resumo da mudança"
```

O script valida divergências, atualiza os arquivos, adiciona entrada no changelog do spec e falha se a versão antiga ainda aparecer fora do histórico.
