# Suporte e troubleshooting

## Matriz de suporte

| Área | Esperado | Observações |
|------|----------|-------------|
| Sistema | Fedora com DNF, Flatpak, Polkit e sessão GTK4/libadwaita | Fora desse ambiente, a UI ou operações podem não funcionar. |
| Pacotes RPM/DNF | Fedora e repositórios configurados no sistema | Leituras usam `dnf -C`; metadados podem estar desatualizados. |
| Flatpak | Flathub remoto configurado | O catálogo vem da API pública do Flathub; falhas de rede mostram estado vazio/erro. |
| Privilégio | `pkexec`/Polkit | Cancelar autenticação não deve alterar o estado exibido. |
| RPM local | Arquivo `.rpm` existente e legível | O DNF resolve dependências e pode propor alterações adicionais. |

## Troubleshooting

### DNF sem cache ou metadados antigos
- Sintoma: listas vazias, erro ao consultar pacotes ou atualizações desatualizadas.
- Ação: execute `sudo dnf makecache` ou `sudo dnf --refresh check-upgrade` em um terminal, depois reabra a página na loja.
- Comportamento esperado: leituras da loja usam cache (`dnf -C`); a verificação de atualizações tenta refresh explícito.

### Autenticação Polkit cancelada
- Sintoma: diálogo de autenticação fechado ou negado.
- Ação: repita a operação e autorize quando desejar.
- Comportamento esperado: a loja informa o cancelamento e não altera o estado instalado/atualizável.

### Flathub indisponível
- Sintoma: catálogo Flatpak vazio, erro de rede ou ícones ausentes.
- Ação: verifique conexão e remoto com `flatpak remotes`; adicione Flathub se necessário.
- Comportamento esperado: a loja não deve travar; operações RPM/DNF continuam independentes.

### Erro em plano/instalação DNF
- Sintoma: diálogo mostra falha antes da execução ou falha parcial.
- Ação: leia a mensagem retornada; teste o comando equivalente no terminal para detalhes.
- Comportamento esperado: falhas reais interrompem a sequência privilegiada; o estado é recarregado quando houve sucesso parcial.

## Limitações conhecidas
- Não há suporte a executar o app como root.
- A prévia DNF depende do formato de saída do DNF e pode ser limitada em casos incomuns.
- O catálogo Flatpak depende da disponibilidade da API do Flathub.
