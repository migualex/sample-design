<h1 align="center">
  <img src="assets/wand.svg" alt="" width="40" align="absmiddle"/>
  Sample Design
</h1>

<p align="center">
  <img src="https://img.shields.io/badge/versão-0.8.7-F5A800" />
  <img src="https://img.shields.io/badge/QGIS-3.40%20a%204.x-589632?logo=qgis&logoColor=white" />
  <img src="https://img.shields.io/badge/licença-GPLv3-5A7080" />
</p>

O Sample Design é um complemento (*plugin*) do QGIS desenvolvido no âmbito do Programa BiomasBR, do Instituto Nacional de Pesquisas Espaciais (INPE), para a coleta interativa de amostras de uso e cobertura da terra. As amostras são usadas no treinamento de modelos de classificação de imagens Sentinel-2 com o pacote [sits](https://e-sensing.github.io/sitsbook/).

O trabalho é organizado em tarefas. Cada analista escolhe um tile da grade do Brazil Data Cube (BDC) (Ferreira *et al.*, 2020) e um conjunto de células desse tile, coleta as amostras sobre as imagens de referência e, ao final, envia o resultado a um servidor central. Toda a comunicação entre o complemento e esse servidor passa por uma interface de programação de aplicações (API) publicada em endereço HTTPS. É por esse caminho que trabalham hoje as equipes dos projetos Vegetação Secundária, no Pantanal, e Não Floresta, na Amazônia, qualquer que seja a rede à qual cada analista esteja conectado.

## Funcionalidades

- Coleta de amostras como quadrados de tamanho pré-definido (10 × 10 pixels) ou polígonos livres, com escala máxima de mapeamento fixada por projeto.
- Distribuição de tarefas por tiles e células da grade BDC, com bloqueio da célula para o analista que a escolheu e acompanhamento do andamento de cada tile.
- Carregamento automático das composições Sentinel-2 do BDC e das camadas de referência do Prodes, recortadas ao tile da tarefa.
- Pacote de trabalho local, em formato GeoPackage, que guarda as amostras durante a coleta e permite interromper e retomar a tarefa.
- Auditoria das amostras, com registro do rótulo atribuído pelo auditor ao lado do rótulo original.
- Lista de classes mantida no servidor e editada por administradores e auditores.
- Consulta da série temporal de índices espectrais e da assinatura espectral de cada amostra.
- Validação de mapas, com geração de pontos e estimativa de acurácia e de áreas ajustadas segundo Olofsson *et al.* (2014).

## Arquitetura de comunicação

### Motivação

As primeiras versões do complemento gravavam as amostras diretamente no banco de dados PostgreSQL/PostGIS. Esse modelo pressupõe que o computador do analista alcance a porta do servidor de banco de dados, o que, na prática, só ocorre dentro da rede interna do INPE ou por meio de uma rede privada virtual (VPN). Exige também que cada estação receba o endereço do servidor e as credenciais do banco, de modo que qualquer cópia do complemento passa a carregar uma senha capaz de alterar todos os dados.

As equipes atuais trabalham em locais diversos, em regime presencial e remoto, e incluem colaboradores de outras instituições. Tornou-se necessário, portanto, um meio de acesso que funcionasse a partir de qualquer conexão à internet, sem exigir configuração de rede por parte do analista e sem expor o banco de dados.

### Diferença em relação aos sistemas institucionais

Sistemas de uso público do INPE, como o TerraBrasilis e as bases de edição multiusuário do TerraAmazon, são hospedados em servidores mantidos pela equipe de infraestrutura, com domínio institucional, endereço público fixo, portas liberadas no *firewall* e certificado digital emitido para o domínio do instituto. O servidor de coleta do Sample Design, por sua vez, é uma estação de trabalho comum, sem endereço público fixo nem portas de entrada abertas.

Para torná-lo acessível, adotou-se o serviço Tailscale Funnel. O servidor estabelece uma conexão de saída com a infraestrutura do Tailscale, que passa a lhe encaminhar as requisições recebidas em um endereço do tipo `https://<nome-do-computador>.<rede>.ts.net`. O certificado desse endereço é emitido e renovado automaticamente, e a criptografia termina no próprio servidor de coleta, cabendo aos servidores intermediários apenas repassar o tráfego cifrado. Os analistas não precisam instalar o Tailscale nem criar conta no serviço. Para eles, o endereço se comporta como o de qualquer página segura da internet e usa a porta 443, normalmente liberada também em redes corporativas e públicas.

A diferença está, portanto, na origem do endereço HTTPS, e não no protocolo. Nos sistemas institucionais, o endereço pertence ao domínio do INPE e depende da infraestrutura do instituto. No Sample Design, ele é fornecido por um serviço externo e pode ser trocado por um endereço institucional sem alteração no complemento, que exige apenas um endereço iniciado por `https://` e uma chave de acesso válida.

### Componentes

No servidor, a cadeia de comunicação tem quatro camadas.

A primeira é o controle de acesso, um pequeno servidor que recebe todas as requisições antes de qualquer outro componente. Cada usuário possui uma chave de acesso individual, que o complemento envia em cada requisição. O servidor guarda apenas o resumo criptográfico (SHA-256) de cada chave, de modo que nem a leitura do arquivo de chaves permite recuperá-las. As chaves têm três perfis: consulta, escrita e administração, este reservado a administradores e auditores, que também podem alterar a lista de classes. Uma chave pode ser revogada a qualquer momento, com efeito imediato. O controle de acesso recusa ainda toda gravação que o complemento não realiza, limitando as escritas às amostras, ao bloqueio de células e, no perfil de administração, às classes. Os acessos e as tentativas recusadas ficam registrados com o nome do dono da chave.

A segunda é o pygeoapi, que publica as tabelas do banco segundo o padrão OGC API – Features (OGC, 2022). Esse padrão descreve o acesso a feições geográficas por meio de requisições HTTP e respostas em GeoJSON. Por ser aberto, permite consultar os mesmos dados com outros programas, inclusive o próprio QGIS, sem depender do complemento.

A terceira é o banco de dados local, em PostgreSQL com a extensão PostGIS, que mantém uma base para cada projeto com as amostras, as células da grade e seu estado de bloqueio, os tiles, a lista de classes e as camadas de referência do Prodes usadas como máscara. O banco e o pygeoapi aceitam conexões apenas do próprio computador (endereço 127.0.0.1), e nenhum deles fica exposto à rede.

A quarta é o banco central de amostras do Programa BiomasBR, onde os dados dos diferentes projetos são reunidos. Cada inserção, alteração ou exclusão de amostra no banco local é reproduzida nele por gatilhos e pela extensão `postgres_fdw`. No projeto Vegetação Secundária, as cópias que falham por indisponibilidade do servidor remoto ficam registradas para reenvio posterior, sem impedir a gravação local. Algumas regras são aplicadas no próprio banco, como a exigência de que o campo de auditoria só seja preenchido junto com o rótulo do auditor e, na Vegetação Secundária, o preenchimento automático da ecorregião. Por estarem no banco, essas regras valem para qualquer versão do complemento em uso.

### Fluxo de uma tarefa

1. O analista entra no complemento, escolhe bioma e projeto e informa o endereço da API e sua chave de acesso. O complemento confirma que a chave pertence ao usuário que fez o login.
2. Na seleção da tarefa, o complemento consulta o estado dos tiles e das células. As células escolhidas são bloqueadas no servidor em nome do analista, o que impede que duas pessoas trabalhem na mesma área.
3. É criado um pacote de trabalho local (arquivo `.gpkg`) com as células, o contorno do tile, as camadas de referência e, na auditoria, as amostras já enviadas pelo intérprete. As imagens Sentinel-2 são lidas diretamente do catálogo do BDC.
4. Durante a coleta, as amostras são gravadas apenas no pacote. Uma queda de conexão não interrompe o trabalho, e o pacote pode ser fechado e reaberto em outro momento.
5. Ao finalizar, o complemento envia as amostras ao servidor e marca as células como concluídas. Se o envio falhar, nada se perde: o trabalho permanece no pacote e pode ser reenviado.

### Justificativa

A arquitetura descrita atende a requisitos que o acesso direto ao banco não satisfazia. Quanto à segurança, o banco de dados deixa de ser alcançável pela rede, nenhuma senha de banco é distribuída e cada acesso fica vinculado a uma chave pessoal e revogável. Quanto à operação, o analista trabalha a partir de qualquer rede e mantém a tarefa em um arquivo local, o que torna a coleta tolerante a conexões instáveis. O uso de um padrão aberto do Open Geospatial Consortium assegura a interoperabilidade, e o registro de acessos, somado à identificação do analista e do auditor em cada amostra, assegura a rastreabilidade. A solução dispensa, ainda, a aquisição de domínio, de endereço público fixo e de servidor dedicado.

A solução tem limitações. O serviço depende de que o computador servidor permaneça ligado durante a campanha de coleta, e o endereço `ts.net` pertence a um fornecedor externo, e não ao domínio institucional. Como o complemento depende apenas de um endereço HTTPS e de uma chave, a migração para um servidor do INPE com domínio próprio pode ser feita sem mudanças no código.

## Projetos atendidos

| Projeto | Geometria | Imagens de referência | Camadas de referência |
|---|---|---|---|
| Vegetação Secundária – Pantanal | quadrados e polígonos | 9 composições Sentinel-2 (julho, agosto e setembro de 2024, 2023 e 2022), em R = B08, G = B11, B = B04 | contramáscara formada pela supressão acumulada até 2000, pelo incremento anual de 2004 a 2023, pelo resíduo até 2023 e pelo marco UE 2020 do Prodes Pantanal |
| Não Floresta – Amazônia | quadrados e polígonos | composições de julho de 2026, 2025 e 2024 com menor cobertura de nuvens, em R = B11, G = B08, B = B04 | contramáscara florestal, hidrografia, supressão, incremento e resíduo do Prodes Não Floresta e camadas do TerraClass |

Os projetos Prodes Amazônia e Prodes Pantanal, assim como a aba de validação, ainda usam a conexão direta ao banco de dados e, por isso, funcionam apenas na rede interna do INPE.

## Requisitos

- QGIS 3.40 ou versão posterior, incluindo a série 4.x.
- Conexão à internet e chave de acesso pessoal à API.
- Biblioteca `psycopg2`, somente para os recursos que usam a conexão direta ao banco (instruções abaixo).

## Instalação

1. Obtenha o arquivo `.zip` do complemento com a coordenação do projeto.
2. Se houver uma versão anterior instalada, desinstale-a em **Complementos → Gerenciar e Instalar Complementos → Instalados**.
3. Acesse **Complementos → Gerenciar e Instalar Complementos → Instalar a partir do ZIP**.
4. Selecione o arquivo e clique em **Instalar complemento**.

### Chave de acesso

A chave de acesso é pessoal e entregue individualmente pela coordenação do projeto. Ela é informada na primeira conexão e pode ser lembrada pelo QGIS do próprio computador, mas nunca é gravada no pacote de trabalho. A chave não deve ser compartilhada, e o complemento recusa a conexão quando a chave informada pertence a outro usuário.

### Instalação do psycopg2 (opcional)

O `psycopg2` deve ser instalado no Python do próprio QGIS e só é necessário para os recursos que usam a conexão direta ao banco.

No Windows, abra o **OSGeo4W Shell** da versão do QGIS em uso, execute o comando abaixo e reinicie o QGIS.

```
python -m pip install --user psycopg2-binary
```

No Linux (Ubuntu/Debian), execute o comando abaixo e reinicie o QGIS.

```
sudo apt install python3-psycopg2
```

Para verificar a instalação, abra **Complementos → Terminal Python** no QGIS e digite `import psycopg2`. Se nenhuma mensagem de erro aparecer, a biblioteca está disponível.

## Configuração

Os parâmetros de conexão direta ao banco de dados não são versionados neste repositório. Para configurá-los, copie o arquivo `db_secrets.example.py` para `db_secrets.py` e informe o endereço do servidor, os usuários e as senhas. Sem esse arquivo, o complemento opera exclusivamente por meio da API, que é o modo de uso das equipes atuais.

## Uso

1. Acione o ícone **Sample Design**, faça o login e escolha bioma e projeto.
2. Informe o endereço da API e a chave de acesso.
3. Selecione o tile e as células da tarefa e escolha onde salvar o pacote de trabalho.
4. Escolha a classe e o modo de desenho e colete as amostras sobre as imagens.
5. Clique em **Finalizar Trabalho** para enviar as amostras e concluir a tarefa.

O procedimento completo, com ilustrações de cada etapa, está no [manual](MANUAL.md).

## Referências

FERREIRA, K. R. *et al.* Earth observation data cubes for Brazil: requirements, methodology and products. *Remote Sensing*, v. 12, n. 24, 4033, 2020.

OLOFSSON, P.; FOODY, G. M.; HEROLD, M.; STEHMAN, S. V.; WOODCOCK, C. E.; WULDER, M. A. Good practices for estimating area and assessing accuracy of land change. *Remote Sensing of Environment*, v. 148, p. 42–57, 2014.

OPEN GEOSPATIAL CONSORTIUM (OGC). *OGC API – Features – Part 1: Core*. Documento OGC 17-069r4. Wayland: OGC, 2022.

## Licença

Distribuído sob a [GNU General Public License v3.0](LICENSE.txt).
