# Manual do Sample Design

Versão 0.8.7 · QGIS 3.40 a 4.x

Coleta de amostras nos projetos atendidos pela API: Vegetação Secundária (Pantanal) e Não Floresta (Amazônia). As figuras usam o projeto Vegetação Secundária, com dados de demonstração; no Não Floresta mudam apenas as imagens, as camadas de referência e as classes.

1. [Instalação](#1-instalação)
2. [Login](#2-login)
3. [Escolha da tarefa](#3-escolha-da-tarefa)
4. [Área de trabalho](#4-área-de-trabalho)
5. [Coleta](#5-coleta)
6. [Abas Connect e Série temporal](#6-abas-connect-e-série-temporal)
7. [Retomar e finalizar](#7-retomar-e-finalizar)
8. [Auditoria](#8-auditoria)
9. [Classes](#9-classes)
10. [Rede interna do INPE](#10-rede-interna-do-inpe)

## 1. Instalação

Desinstale a versão anterior, se houver, e instale o `.zip` em **Complementos → Gerenciar e Instalar Complementos → Instalar a partir do ZIP**. O ícone aparece na barra de ferramentas.

<p align="center"><img src="figures/01_barra_ferramentas.png" alt="Ícone do Sample Design" width="90"/></p>

Clique no ícone para abrir o painel. **Entrar** inicia uma sessão; **Abrir workspace** reabre um pacote salvo (seção 7).

<p align="center"><img src="figures/02_painel_inicial.png" alt="Painel antes do login" width="430"/></p>

## 2. Login

Informe usuário (`nome.sobrenome`, o mesmo da chave de acesso), uma senha, bioma e projeto. Guarde a senha: ela protege o pacote de trabalho e é pedida para reabri-lo e para finalizar. Marque **Entrar como auditor** apenas para auditar (seção 8).

<p align="center"><img src="figures/03_login.png" alt="Login" width="360"/></p>

Em seguida, informe o endereço da API e a sua chave de acesso pessoal e clique em **Conectar e continuar**. **Lembrar a chave neste computador** evita digitá-la de novo. A conexão é recusada se a chave pertencer a outro usuário.

<p align="center"><img src="figures/04_api_endereco_chave.png" alt="Endereço da API e chave" width="560"/></p>

## 3. Escolha da tarefa

Selecione o tile na lista, que mostra o responsável e as datas de interpretação e auditoria de cada um, e clique em **Próximo**.

<p align="center"><img src="figures/05_checkout_tiles.png" alt="Lista de tiles" width="100%"/></p>

Selecione as células, na lista ou no desenho da grade, e clique em **Próximo**. Cinza claro indica célula livre; vermelho, bloqueada por outro analista; verde, finalizada; azul, selecionada. As células escolhidas ficam bloqueadas em seu nome até a finalização.

<p align="center"><img src="figures/06_checkout_celulas.png" alt="Seleção das células" width="100%"/></p>

Escolha onde salvar o pacote de trabalho (`workspace_<projeto>_<tile>.gpkg`) e clique em **Salvar e continuar**. Se já houver um pacote em andamento para a mesma tarefa, ele é retomado.

<p align="center"><img src="figures/07_pacote.png" alt="Local do pacote" width="620"/></p>

## 4. Área de trabalho

O complemento carrega as imagens Sentinel-2 do tile, a contramáscara, o contorno do tile e das células e a camada de amostras, e aproxima o mapa da tarefa.

<p align="center"><img src="figures/08a_visao_geral.png" alt="Visão geral da tarefa" width="100%"/></p>

<p align="center"><img src="figures/10_camadas.png" alt="Painel de camadas" width="300"/></p>

- **Vegetação Secundária Pantanal [usuário]**: amostras, uma cor por classe.
- **Tile Ativo** e **Grid Ativo**: limites do tile e das células.
- **Contramáscara do tile**: escurece as áreas fora do desmatamento do Prodes.
- **Imagens BDC**: um grupo por imagem, com data e cobertura de nuvens. Na Vegetação Secundária são nove (julho a setembro de 2024, 2023 e 2022) em R = B08, G = B11, B = B04.

## 5. Coleta

<p align="center"><img src="figures/08_janela_trabalho.png" alt="Janela de coleta" width="100%"/></p>

<p align="center"><img src="figures/09_painel_coleta.png" alt="Painel Coleta" width="400"/></p>

1. Escolha a **Classe**.
2. Aproxime o mapa até a escala máxima do projeto (1:10.000) ou mais.
3. Escolha o **Modo de desenho**:
   - **Quadrado pré-definido**: cada clique cria um quadrado de 10 × 10 pixels (100 × 100 m);
   - **Polígono livre**: clique em cada vértice e feche com o botão direito.

<p align="center"><img src="figures/11_amostras_mapa.png" alt="Amostras sobre a imagem" width="100%"/></p>

**Rotacionar Feição** gira um quadrado selecionado, com a camada em edição. **Desfazer** e **Refazer** atuam sobre as últimas alterações. O quadro **Amostras** mostra as amostras do pacote (**Sessão**) e as já enviadas pela equipe (**Totais**), com filtros por tile, ecorregião e analista.

<p align="center"><img src="figures/14_totais.png" alt="Aba Totais" width="380"/></p>

## 6. Abas Connect e Série temporal

Na aba **Connect**, **▲ Anterior** e **▼ Próxima** (ou as setas do teclado) alternam as imagens; **F9** volta à coleta.

<p align="center"><img src="figures/12_connect.png" alt="Aba Connect" width="430"/></p>

Na aba **Série temporal**, selecione amostras no mapa, escolha bandas, índices e período e clique em **Selecionadas no mapa**. O gráfico mostra a mediana dos pixels de cada amostra, original ou suavizada (Savitzky-Golay), seguido da assinatura espectral da imagem em exibição.

<p align="center"><img src="figures/13b_serie_temporal_completa.png" alt="Aba Série temporal" width="440"/></p>

## 7. Retomar e finalizar

As amostras são gravadas no pacote ao serem desenhadas; o QGIS pode ser fechado sem perda, e as células continuam bloqueadas. **Salvar workspace** guarda também camadas, estilos e ajustes do projeto. Para continuar, use **Abrir workspace**, escolha o pacote e digite a senha do login.

<p align="center"><img src="figures/18_abrir_workspace.png" alt="Abrir pacote" width="480"/></p>

Ao concluir as células, clique em **Finalizar Trabalho**, confira o endereço da API e a chave, confirme usuário e senha e clique em **Finalizar e enviar**. As amostras são enviadas e as células, finalizadas. Se o envio falhar, os dados permanecem no pacote e as células, bloqueadas, até nova tentativa.

<p align="center"><img src="figures/16_finalizar.png" alt="Finalizar o trabalho" width="560"/></p>

## 8. Auditoria

Exige chave com perfil de auditor e login com **Entrar como auditor**. Só podem ser escolhidas células com interpretação finalizada, e o pacote traz as amostras do intérprete.

<p align="center"><img src="figures/32_checkout_auditoria_celulas.png" alt="Células na auditoria" width="100%"/></p>

<p align="center"><img src="figures/35_auditoria_selecao.png" alt="Amostras do intérprete" width="100%"/></p>

Para corrigir uma amostra, selecione-a no mapa, escolha a classe correta e clique em **Reclass (Auditoria)**. A nova classe vai para `label_audit` e o auditor para `audit`; a classe original (`label`) é mantida. A opção **EXCLUIR** marca a amostra para descarte. Na finalização, as amostras não reclassificadas são registradas como confirmadas pelo auditor. A aba **Auditoria** do quadro **Amostras** acompanha o total auditado.

<p align="center"><img src="figures/37_painel_auditoria.png" alt="Painel no modo auditoria" width="400"/></p>

## 9. Classes

Administradores e auditores editam a lista de classes em **Gerenciar classes**: adicionar, remover, reordenar e mudar a cor. A lista salva vale para toda a equipe.

<p align="center"><img src="figures/15_gerenciar_classes.png" alt="Gerenciar classes" width="520"/></p>

## 10. Rede interna do INPE

Os projetos Prodes Amazônia e Prodes Pantanal e a aba **Validação** usam a conexão direta ao banco e funcionam apenas na rede interna (ver [README](README.md)). O login confere a senha no banco, e **Criar conta** cadastra novos usuários. As amostras são gravadas diretamente na camada `[Projeto] [Bioma] [usuário]`; **Atualizar mapa** recarrega os dados, e **Gerenciar usuários** permite ao administrador conceder ou retirar os perfis de administrador e auditor.

<p align="center">
  <img src="figures/03b_login_rede_interna.png" alt="Login na rede interna" width="320"/>
  &nbsp;&nbsp;
  <img src="figures/03c_criar_conta.png" alt="Criar conta" width="320"/>
</p>
