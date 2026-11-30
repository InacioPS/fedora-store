# Roteiro de smoke manual

Tempo alvo: < 15 minutos. Execute em uma sessão gráfica Fedora com rede e Polkit.

## Preparação
- [ ] Abra o app com `python -m fedora_store`.
- [ ] Confirme que a janela carrega sem traceback.

## Catálogo e busca
- [ ] Na página Explorar, verifique se pacotes aparecem.
- [ ] Busque por um pacote conhecido (ex.: `vim`) e abra o detalhe.

## Instalação e remoção DNF
- [ ] Em um pacote pequeno não crítico, clique em Instalar.
- [ ] Confirme que o diálogo de revisão mostra operação/origem/plano ou mensagem.
- [ ] Autorize no Polkit e confirme que a ação muda para Remover sem reiniciar.
- [ ] Remova o mesmo pacote e confirme que a ação volta para Instalar.

## Atualizações
- [ ] Abra Atualizações.
- [ ] Se houver atualização, valide a contagem e o botão Atualizar; se não houver, valide o estado "Tudo em dia".

## COPR
- [ ] Abra COPR, pesquise um projeto e confira que a origem COPR fica explícita.
- [ ] Não habilite COPR desconhecido durante smoke.

## Flatpak
- [ ] Abra Flatpak/Explorar Flatpak conforme a UI.
- [ ] Confirme carregamento do catálogo ou mensagem clara de indisponibilidade.
- [ ] Se instalar/remover, confirme que apenas o item muda de estado.

## RPM local
- [ ] Abra RPM local e selecione um `.rpm`.
- [ ] Confirme nome, versão, arquitetura, tamanho, resumo e aviso de fonte local.
- [ ] Cancele no diálogo para validar que nada é executado.

## Resultado
- [ ] Sem travamentos, sem mudanças silenciosas e sem execução como root.
