<h1 align="center">
  <img src="assets/wand.svg" alt="" width="40" align="absmiddle"/>
  Sample Design
</h1>

<p align="center">
  <img src="https://img.shields.io/badge/versão-0.8.7-F5A800" />
  <img src="https://img.shields.io/badge/QGIS-3.40%20a%204.x-589632?logo=qgis&logoColor=white" />
  <img src="https://img.shields.io/badge/licença-GPLv3-5A7080" />
</p>

## Apresentação

O Sample Design é um complemento do QGIS desenvolvido no âmbito do Programa BiomasBR, do Instituto Nacional de Pesquisas Espaciais (INPE), para apoiar a coleta de amostras de uso e cobertura da terra empregadas no treinamento de classificadores de séries temporais de imagens Sentinel-2 com o pacote [sits](https://e-sensing.github.io/sitsbook/). O complemento reúne, em um único ambiente, a distribuição das tarefas entre os analistas, a interpretação visual das imagens, o registro das amostras, a auditoria por um segundo intérprete e a consulta às séries temporais dos pontos coletados. Inclui ainda um módulo de validação de mapas baseado nas boas práticas de avaliação de acurácia propostas por Olofsson *et al.* (2014).

O desenvolvimento foi motivado pela necessidade de padronizar o trabalho de equipes numerosas, distribuídas em diferentes instituições, que coletam amostras simultaneamente sobre as mesmas regiões. Sem um mecanismo de coordenação, essa situação favorece a sobreposição de áreas interpretadas, a variação de critérios entre analistas e a perda de rastreabilidade sobre a autoria e a revisão de cada amostra.

## Procedimento de coleta

A unidade de trabalho adotada é a célula da grade de tiles do Brazil Data Cube (BDC), definida por Ferreira *et al.* (2020). Cada tarefa corresponde a um conjunto de células de um mesmo tile, que permanecem bloqueadas em nome do analista desde a seleção até a finalização. Esse bloqueio impede que duas pessoas interpretem a mesma área e permite acompanhar, para cada célula, quem a interpretou, quem a auditou e em que datas.

As amostras são delimitadas por interpretação visual sobre composições coloridas Sentinel-2/MSI obtidas do catálogo STAC do BDC. Para cada projeto, o complemento seleciona automaticamente, em cada mês de referência, a imagem com menor cobertura de nuvens, e apresenta as composições em uma sequência temporal que auxilia a distinção entre classes de comportamento sazonal semelhante. A geometria da amostra pode ser um quadrado de 10 × 10 pixels (100 × 100 m), compatível com a resolução espacial das bandas utilizadas, ou um polígono livre, destinado a feições de forma irregular. A coleta só é permitida em escala igual ou maior que 1:10.000, o que uniformiza o nível de detalhe da interpretação. Para restringir a busca às áreas de interesse, as regiões situadas fora do domínio de cada projeto são cobertas por uma contramáscara derivada dos mapeamentos do Prodes.

A qualidade das amostras é verificada em uma etapa de auditoria, executada por um segundo intérprete sobre as células já finalizadas. O auditor revisa as amostras do intérprete e registra a classe corrigida em um campo próprio, preservando a classe original, de modo que a concordância entre intérpretes possa ser quantificada posteriormente. Quando o auditor não altera uma amostra, a finalização da auditoria a registra como confirmada. O complemento também extrai a série temporal das amostras selecionadas, calculada pela mediana dos pixels contidos em cada geometria e opcionalmente suavizada pelo filtro de Savitzky-Golay, o que permite verificar a coerência temporal da classe atribuída antes do envio.

## Arquitetura de comunicação

Nas primeiras versões, o complemento gravava as amostras diretamente no banco de dados PostgreSQL do programa. Essa configuração exigia acesso à porta do banco, disponível apenas na rede interna do INPE, e obrigava a distribuir as credenciais do banco a cada estação de trabalho. À medida que as equipes passaram a atuar em outras instituições e em trabalho remoto, tornou-se necessário um meio de acesso que funcionasse em qualquer conexão à internet sem expor o banco de dados. Os projetos Vegetação Secundária (Pantanal) e Não Floresta (Amazônia) passaram então a operar exclusivamente por meio de uma interface de programação (API) publicada em endereço HTTPS.

A publicação dessa API difere da adotada em sistemas institucionais como o TerraBrasilis e o TerraAmazon, hospedados em servidores com domínio do INPE, endereço IP fixo e portas liberadas pela equipe de infraestrutura. O servidor de coleta é uma estação de trabalho comum, sem endereço público nem portas de entrada abertas. Para torná-lo acessível, utiliza-se o serviço Tailscale Funnel, no qual o próprio servidor estabelece uma conexão de saída com a infraestrutura do Tailscale, que passa a lhe encaminhar as requisições recebidas em um endereço do tipo `https://<computador>.<rede>.ts.net`. O certificado digital é emitido e renovado automaticamente, a criptografia é encerrada no próprio servidor e os analistas não precisam instalar nenhum programa além do QGIS. Em ambos os casos o protocolo é o mesmo; o que muda é a origem do endereço HTTPS. Como o complemento depende apenas desse endereço e de uma chave de acesso, a eventual migração para um domínio institucional não exige alteração no código.

No servidor, cada requisição atravessa quatro camadas. A primeira é um serviço de controle de acesso que exige uma chave individual, armazena apenas o resumo criptográfico SHA-256 das chaves, distingue os perfis de consulta, escrita e administração, aceita somente as operações de gravação previstas pelo complemento e registra todos os acessos. A segunda é o servidor pygeoapi, que publica as tabelas segundo o padrão OGC API – Features (OGC, 2022). A terceira é um banco PostgreSQL/PostGIS local, com uma base para cada projeto contendo as amostras, as células e seu estado de bloqueio, os tiles, as classes e as camadas de referência do Prodes; tanto esse banco quanto o pygeoapi aceitam conexões apenas do próprio computador. A quarta é o banco central de amostras do BiomasBR, para o qual cada inserção, alteração ou exclusão é replicada por gatilhos e pela extensão `postgres_fdw`. Regras como o preenchimento da ecorregião e a restrição do campo de auditoria às amostras reclassificadas são aplicadas no banco e, portanto, valem para qualquer versão do complemento.

Do lado do analista, as amostras são gravadas em um pacote de trabalho local no formato GeoPackage e só são enviadas ao servidor na finalização da tarefa. Esse desenho torna a coleta tolerante a interrupções da conexão, permite encerrar o QGIS e retomar a tarefa posteriormente e reduz o tráfego de rede a uma única transação por tarefa. Entre as limitações da solução estão a dependência de que o computador servidor permaneça ligado durante a campanha de coleta e o uso de um endereço fornecido por terceiro. Em contrapartida, ela isola o banco de dados da rede, vincula cada acesso a uma chave pessoal e revogável, baseia-se em um padrão aberto e dispensa a contratação de domínio, endereço fixo ou servidor dedicado.

## Projetos atendidos

A Tabela 1 resume a configuração dos projetos que utilizam a API. Os projetos Prodes Amazônia e Prodes Pantanal, assim como o módulo de validação, ainda utilizam a conexão direta ao banco de dados e, por esse motivo, funcionam apenas na rede interna do INPE.

**Tabela 1.** Imagens e camadas de referência por projeto.

| Projeto | Imagens de referência | Camadas de referência |
|---|---|---|
| Vegetação Secundária – Pantanal | julho, agosto e setembro de 2024, 2023 e 2022; R = B08, G = B11, B = B04 | contramáscara formada pela supressão acumulada, pelos incrementos de 2004 a 2023, pelo resíduo e pelo marco UE 2020 do Prodes Pantanal |
| Não Floresta – Amazônia | julho de 2026, 2025 e 2024; R = B11, G = B08, B = B04 | contramáscara florestal, hidrografia, supressão, incremento e resíduo do Prodes Não Floresta; TerraClass 2024 |

## Instalação e uso

O complemento requer o QGIS 3.40 ou versão posterior, incluindo a série 4.x, e uma chave de acesso pessoal fornecida pela coordenação do projeto. Para instalá-lo, deve-se remover a versão anterior, se houver, e carregar o arquivo `.zip` em **Complementos → Gerenciar e Instalar Complementos → Instalar a partir do ZIP**. A conexão direta ao banco de dados, utilizada apenas na rede interna, depende adicionalmente da biblioteca `psycopg2` no Python do QGIS e do arquivo de configuração `db_secrets.py`, criado a partir do modelo `db_secrets.example.py` e mantido fora do controle de versão. Os procedimentos de coleta, finalização e auditoria estão descritos no [manual de uso](MANUAL.md).

## Referências

FERREIRA, K. R. *et al.* Earth observation data cubes for Brazil: requirements, methodology and products. *Remote Sensing*, v. 12, n. 24, 4033, 2020.

OLOFSSON, P.; FOODY, G. M.; HEROLD, M.; STEHMAN, S. V.; WOODCOCK, C. E.; WULDER, M. A. Good practices for estimating area and assessing accuracy of land change. *Remote Sensing of Environment*, v. 148, p. 42–57, 2014.

OPEN GEOSPATIAL CONSORTIUM (OGC). *OGC API – Features – Part 1: Core*. Documento OGC 17-069r4. Wayland: OGC, 2022.

## Licença

O Sample Design é software livre, distribuído sob os termos da [GNU General Public License v3.0](LICENSE.txt). O código pode ser utilizado, modificado e redistribuído, desde que as versões derivadas mantenham a mesma licença.
