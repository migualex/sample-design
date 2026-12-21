# Manual do Sample Design

Versão 0.8.7 · QGIS 3.40 a 4.x

Este manual descreve, passo a passo, a coleta de amostras com o Sample Design nos projetos atendidos pela API: Vegetação Secundária (Pantanal) e Não Floresta (Amazônia). As figuras foram feitas no projeto Vegetação Secundária, com usuário e dados de demonstração. No Não Floresta, as telas são as mesmas e mudam apenas as imagens, as camadas de referência e a lista de classes.

## Sumário

1. [Antes de começar](#1-antes-de-começar)
2. [Entrar no sistema](#2-entrar-no-sistema)
3. [Escolher a tarefa](#3-escolher-a-tarefa)
4. [A área de trabalho](#4-a-área-de-trabalho)
5. [Coletar amostras](#5-coletar-amostras)
6. [Navegar entre as imagens (aba Connect)](#6-navegar-entre-as-imagens-aba-connect)
7. [Série temporal](#7-série-temporal)
8. [Interromper e retomar o trabalho](#8-interromper-e-retomar-o-trabalho)
9. [Finalizar o trabalho](#9-finalizar-o-trabalho)
10. [Auditoria](#10-auditoria)
11. [Gerenciar classes](#11-gerenciar-classes)
12. [Rede interna do INPE](#12-rede-interna-do-inpe)
13. [Problemas comuns](#13-problemas-comuns)

---

## 1. Antes de começar

Você vai precisar de:

- QGIS 3.40 ou mais recente (a série 4.x também é suportada);
- o arquivo `.zip` do complemento, fornecido pela coordenação do projeto;
- a sua **chave de acesso** à API, que é pessoal e começa com `sd_`;
- o **endereço da API**, também informado pela coordenação.

### Instalação

1. Se houver uma versão anterior do Sample Design instalada, desinstale-a primeiro em **Complementos → Gerenciar e Instalar Complementos → Instalados**.
2. Em **Complementos → Gerenciar e Instalar Complementos → Instalar a partir do ZIP**, selecione o arquivo e clique em **Instalar complemento**.
3. O ícone do Sample Design aparece na barra de ferramentas e no menu **Complementos**.

<p align="center"><img src="figures/01_barra_ferramentas.png" alt="Ícone do Sample Design na barra de ferramentas" width="90"/></p>

### Abrir o painel

Clique no ícone. O painel do Sample Design abre no lado direito da janela, ainda sem sessão ativa. O botão **Entrar** inicia uma sessão de coleta. O botão **Abrir workspace** reabre um trabalho salvo no computador (seção 8).

<p align="center"><img src="figures/02_painel_inicial.png" alt="Painel do Sample Design antes do login" width="430"/></p>

---

## 2. Entrar no sistema

### 2.1 Login

Clique em **Entrar** e preencha:

- **Usuário**: o seu nome de usuário no formato `nome.sobrenome`, o mesmo cadastrado na sua chave de acesso;
- **Senha**: escolha uma senha e guarde-a. Ela protege o pacote de trabalho e será pedida para reabrir o pacote e para finalizar a tarefa;
- **Bioma** e **Projeto**: por exemplo, Pantanal e Vegetação Secundária;
- **Entrar como auditor**: marque somente se você faz a auditoria e a sua chave tem esse perfil (seção 10).

<p align="center"><img src="figures/03_login.png" alt="Tela de login" width="360"/></p>

### 2.2 Endereço da API e chave de acesso

Em seguida, aparece a tela da API. Informe o endereço (sempre iniciado por `https://`) e cole a chave de acesso. **Testar conexão** confere os dados antes de seguir. Marque **Lembrar a chave neste computador** para não precisar digitá-la de novo nesta máquina. Clique em **Conectar e continuar**.

<p align="center"><img src="figures/04_api_endereco_chave.png" alt="Tela de endereço da API e chave de acesso" width="560"/></p>

> A chave é pessoal. Se ela pertencer a outro usuário, o complemento recusa a conexão. Não envie a sua chave a colegas nem a publique em grupos.

---

## 3. Escolher a tarefa

A tarefa é composta por um **tile** e por uma ou mais **células** desse tile. A janela de escolha tem duas etapas.

### 3.1 Lista de tiles

A primeira etapa mostra o usuário, o projeto e a fase (Interpretação ou Auditoria) e lista os tiles com a situação de cada um: responsável, datas de início e fim da interpretação e dados da auditoria. Use **Filtrar tile** para localizar um código, selecione a linha e clique em **Próximo**.

<p align="center"><img src="figures/05_checkout_tiles.png" alt="Lista de tiles" width="100%"/></p>

### 3.2 Seleção das células

A segunda etapa mostra as células do tile, em lista e em um desenho da grade. As cores indicam a situação de cada célula:

| Cor | Situação |
|---|---|
| Cinza claro | Livre, pode ser escolhida |
| Vermelho | Bloqueada por outro analista |
| Verde | Interpretação finalizada |
| Cinza | Auditada (aparece apenas no modo auditoria) |
| Azul | Selecionada por você |

Clique nas células desejadas, na lista ou no desenho, e depois em **Próximo**. As células escolhidas ficam bloqueadas em seu nome na API e nenhum outro analista consegue selecioná-las até que você finalize o trabalho.

<p align="center"><img src="figures/06_checkout_celulas.png" alt="Seleção das células" width="100%"/></p>

### 3.3 Onde salvar o pacote

O complemento pergunta onde salvar o **pacote de trabalho**, um arquivo `.gpkg` que guarda as amostras enquanto você coleta. O nome sugerido segue o padrão `workspace_<projeto>_<tile>.gpkg`. Escolha uma pasta de fácil acesso e clique em **Salvar e continuar**.

<p align="center"><img src="figures/07_pacote.png" alt="Escolha do local do pacote de trabalho" width="620"/></p>

Se já existir um pacote em andamento para a mesma tarefa, o complemento avisa e retoma o trabalho a partir dele.

---

## 4. A área de trabalho

Depois da escolha, o complemento monta o projeto: carrega as imagens Sentinel-2 do tile, a contramáscara, a grade com as células da tarefa e a camada de amostras, e aproxima o mapa da área de trabalho.

<p align="center"><img src="figures/08a_visao_geral.png" alt="Visão geral das células da tarefa" width="100%"/></p>

As camadas criadas são:

- **Vegetação Secundária Pantanal [usuário]**: a camada onde as suas amostras são gravadas, com uma cor por classe;
- **Tile Ativo** e **Grid Ativo**: o contorno do tile e das células da tarefa;
- **Contramáscara do tile**: cobre em preto translúcido as áreas fora do desmatamento mapeado pelo Prodes, para que a coleta se concentre onde pode haver vegetação secundária;
- **Imagens BDC**: um grupo por imagem, com o mês, o dia e a cobertura de nuvens no nome.

<p align="center"><img src="figures/10_camadas.png" alt="Painel de camadas" width="300"/></p>

No projeto Vegetação Secundária são nove imagens: julho, agosto e setembro de 2024, 2023 e 2022, cada uma a composição de 16 dias com menor cobertura de nuvens no mês, exibidas na combinação R = B08, G = B11, B = B04. No Não Floresta são três imagens de julho, na combinação R = B11, G = B08, B = B04, acompanhadas dos contornos de referência do Prodes Não Floresta e das camadas do TerraClass.

A barra azul no canto inferior esquerdo mostra qual imagem está ligada no momento.

---

## 5. Coletar amostras

<p align="center"><img src="figures/08_janela_trabalho.png" alt="Janela de trabalho durante a coleta" width="100%"/></p>

O painel **Coleta** reúne as ferramentas da coleta.

<p align="center"><img src="figures/09_painel_coleta.png" alt="Painel Coleta completo" width="400"/></p>

### 5.1 Sessão e área de trabalho

O quadro **Sessão** mostra o usuário e o projeto e contém o botão **Sair**. O quadro **Área de Trabalho** mostra o tile e as células da tarefa, o nome do pacote e quantas amostras ainda não foram enviadas, alteradas ou excluídas. Os botões **Finalizar Trabalho** e **Salvar workspace** são explicados nas seções 8 e 9.

### 5.2 Classe

Escolha a classe na lista antes de desenhar. A faixa colorida abaixo da lista mostra a cor da classe no mapa.

### 5.3 Escala máxima

A coleta só é aceita em escala igual ou mais aproximada que a escala máxima do projeto, 1:10.000 nos projetos atuais. Se o mapa estiver mais afastado, aproxime antes de desenhar. Apenas administradores alteram esse valor.

### 5.4 Modo de desenho

- **Quadrado pré-definido**: cada clique com o botão esquerdo cria um quadrado de 10 × 10 pixels (100 × 100 m) centrado no ponto clicado. O contorno do quadrado acompanha o cursor antes do clique.
- **Polígono livre**: clique com o botão esquerdo em cada vértice e, para fechar o polígono, clique com o botão direito. São necessários pelo menos três vértices.

<p align="center"><img src="figures/11_amostras_mapa.png" alt="Amostras desenhadas sobre a imagem" width="100%"/></p>

### 5.5 Rotacionar feição

Disponível no modo **Quadrado pré-definido**, permite girar um quadrado para alinhá-lo ao alvo. Ative a edição da camada de amostras, selecione o quadrado no mapa, clique em **Rotacionar Feição** e arraste sobre a seleção para girá-la.

### 5.6 Desfazer e refazer

**Desfazer** remove a última amostra criada ou alteração feita, e **Refazer** restaura o que foi desfeito. As operações valem para o pacote de trabalho.

### 5.7 Contagem de amostras

O quadro **Amostras** tem duas abas:

- **Sessão**: total de amostras do seu pacote, com gráfico por classe e filtros por tile e ecorregião;
- **Totais**: amostras já enviadas ao servidor por toda a equipe, com filtros por analista, tile e ecorregião.

<p align="center"><img src="figures/14_totais.png" alt="Aba Totais" width="380"/></p>

A caixa de mensagens, no fim do painel, registra cada amostra salva e os avisos do complemento.

---

## 6. Navegar entre as imagens (aba Connect)

A aba **Connect** facilita a comparação entre as imagens do tile. **▲ Anterior** e **▼ Próxima**, ou as setas do teclado, ligam uma imagem por vez, na ordem do painel de camadas. A tecla **F9** volta para a aba Coleta. **Remover** retira as imagens do projeto.

<p align="center"><img src="figures/12_connect.png" alt="Aba Connect" width="430"/></p>

O botão **Token BIG/BDC** só é necessário se as imagens deixarem de carregar por falta de autorização no Brazil Data Cube.

---

## 7. Série temporal

A aba **Série temporal** mostra a evolução de índices espectrais nas amostras selecionadas, a partir do cubo Sentinel-2 do BDC.

1. Selecione uma ou mais amostras no mapa com a ferramenta de seleção do QGIS.
2. Na aba **Série temporal**, escolha as bandas e os índices (NDVI e NBR vêm marcados) e o período.
3. Clique em **Selecionadas no mapa**.

O gráfico mostra a mediana dos pixels de cada polígono. As opções **Original** e **Suavizada** exibem a série bruta e a série filtrada pelo método de Savitzky-Golay, cuja janela e grau podem ser ajustados. Abaixo do gráfico aparecem a assinatura espectral da imagem em exibição e a lista das amostras carregadas. Clique em uma amostra da lista para ver só ela e destacá-la no mapa.

<p align="center"><img src="figures/13b_serie_temporal_completa.png" alt="Aba Série temporal" width="440"/></p>

---

## 8. Interromper e retomar o trabalho

As amostras ficam gravadas no pacote assim que são desenhadas. Você pode fechar o QGIS a qualquer momento sem perder a coleta, e as células continuam bloqueadas em seu nome.

**Salvar workspace** grava no pacote, além das amostras, as camadas, os estilos e os ajustes do projeto, para que a área de trabalho volte igual quando o pacote for reaberto.

Para continuar depois:

1. Abra o painel do Sample Design e clique em **Abrir workspace**.
2. Escolha o arquivo do pacote, confira o usuário e digite a senha usada no login.
3. Clique em **Conectar**.

<p align="center"><img src="figures/18_abrir_workspace.png" alt="Abrir um pacote de trabalho" width="480"/></p>

O pacote também é retomado automaticamente quando você faz o login e escolhe de novo o mesmo tile e as mesmas células.

---

## 9. Finalizar o trabalho

Quando terminar todas as células da tarefa, clique em **Finalizar Trabalho**. A janela de finalização mostra a API de destino, preenchida com o endereço gravado no pacote. Confira o endereço e a chave, digite usuário e senha no campo **Confirme** e clique em **Finalizar e enviar**.

<p align="center"><img src="figures/16_finalizar.png" alt="Finalizar o trabalho" width="560"/></p>

O complemento envia as amostras do pacote ao servidor e marca as células como finalizadas. Se o envio falhar, por exemplo por falta de conexão, nada é perdido: as células continuam bloqueadas, as amostras continuam no pacote e você pode tentar de novo mais tarde.

Depois da finalização, o pacote fica marcado como finalizado e não pode mais ser aberto para coleta. Para começar outra tarefa, clique em **Selecionar Tile / Células**.

Para encerrar a sessão sem finalizar, clique em **Sair**. A coleta fica guardada no pacote.

---

## 10. Auditoria

A auditoria revisa as amostras de células já finalizadas pelos intérpretes. Ela exige uma chave de acesso com perfil de auditor.

### 10.1 Entrar como auditor

No login, marque **Entrar como auditor**. Na escolha da tarefa, a fase aparece como **Auditoria**, e só podem ser selecionadas células com a interpretação finalizada. O pacote de auditoria traz as amostras já enviadas pelo intérprete.

<p align="center"><img src="figures/32_checkout_auditoria_celulas.png" alt="Seleção de células na auditoria" width="100%"/></p>

### 10.2 Reclassificar amostras

1. Selecione no mapa as amostras que precisam de correção.
2. Escolha a classe correta na lista.
3. Clique em **Reclass (Auditoria)** e confirme.

<p align="center"><img src="figures/35_auditoria_selecao.png" alt="Amostras do intérprete carregadas no pacote de auditoria" width="100%"/></p>

Se nenhuma amostra estiver selecionada, o complemento avisa e ativa a ferramenta de seleção do QGIS. A reclassificação grava a nova classe no campo `label_audit` e o seu usuário no campo `audit`, sem alterar a classe original (`label`). Para indicar que uma amostra deve ser descartada, escolha a opção **EXCLUIR** da lista e reclassifique.

Os campos de auditoria só são preenchidos quando há reclassificação. Desenhar novas amostras com a opção de auditor marcada não preenche `audit`. Essa regra também é aplicada no banco de dados, e vale para versões anteriores do complemento.

### 10.3 Concordância e finalização

Ao finalizar a auditoria, as amostras do intérprete que não foram reclassificadas são registradas como confirmadas: recebem a própria classe em `label_audit` e o nome do auditor em `audit`. As células passam então à situação de auditadas.

A aba **Auditoria**, no quadro **Amostras**, mostra quantas amostras já foram auditadas, com filtros por analista, tile e ecorregião.

<p align="center"><img src="figures/37_painel_auditoria.png" alt="Painel no modo auditoria" width="400"/></p>

---

## 11. Gerenciar classes

Administradores e auditores veem o botão **Gerenciar classes** no quadro **Classe**. Nele é possível adicionar uma classe, alterar a cor, remover e mudar a ordem da lista. Ao salvar, a nova lista é gravada no servidor e passa a valer para toda a equipe.

<p align="center"><img src="figures/15_gerenciar_classes.png" alt="Gerenciar classes" width="520"/></p>

---

## 12. Rede interna do INPE

Os projetos Prodes Amazônia e Prodes Pantanal e a aba **Validação** ainda usam a conexão direta ao banco de dados e funcionam somente na rede interna do INPE, com a biblioteca `psycopg2` instalada (ver o [README](README.md)). Nesse modo, o login confere a senha no banco, e o link **Criar conta** permite o cadastro de novos usuários.

<p align="center">
  <img src="figures/03b_login_rede_interna.png" alt="Login na rede interna" width="320"/>
  &nbsp;&nbsp;
  <img src="figures/03c_criar_conta.png" alt="Criar conta" width="320"/>
</p>

Após o login, é carregada a camada `[Projeto] [Bioma] [usuário]`, ligada diretamente ao banco, e as amostras são gravadas nela no momento em que são desenhadas. O botão **Atualizar mapa** recarrega os dados do banco, e administradores encontram o botão **Gerenciar usuários**, que concede ou retira as permissões de administrador e de auditor.

---

## 13. Problemas comuns

**"Esta chave de acesso é de outro usuário."** O usuário digitado no login precisa ser o mesmo da chave. Confira a grafia (`nome.sobrenome`) e use a sua própria chave.

**A API não responde.** Verifique a conexão com a internet e o endereço, que deve começar com `https://`. Use **Testar conexão**. Se o problema continuar, avise a coordenação: o servidor pode estar desligado.

**A célula que eu queria está vermelha.** Ela está bloqueada por outro analista. Escolha outra célula ou fale com a coordenação.

**As imagens não carregam.** Confira a conexão e, na aba **Connect**, use **Token BIG/BDC** se o complemento indicar falta de autorização no Brazil Data Cube.

**O envio falhou na finalização.** As amostras continuam no pacote e as células, bloqueadas. Tente finalizar de novo mais tarde. Não apague o arquivo `.gpkg`.

**Perdi a senha do pacote.** A senha não pode ser recuperada. Fale com a coordenação para liberar as células, e a tarefa precisará ser refeita.

**Atualizei o complemento e algo não funciona.** Desinstale a versão anterior, reinicie o QGIS e instale a nova versão a partir do `.zip`.
