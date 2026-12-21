<h1 align="center">
  <img src="assets/wand.svg" alt="" width="40" align="absmiddle"/>
  Sample Design
</h1>

<p align="center">
  <img src="https://img.shields.io/badge/versão-0.8.7-F5A800" />
  <img src="https://img.shields.io/badge/QGIS-3.40%20a%204.x-589632?logo=qgis&logoColor=white" />
  <img src="https://img.shields.io/badge/licença-GPLv3-5A7080" />
</p>

O Sample Design é um complemento do QGIS desenvolvido no Programa BiomasBR, do Instituto Nacional de Pesquisas Espaciais (INPE), para a coleta de amostras de uso e cobertura da terra destinadas ao treinamento de classificadores de imagens Sentinel-2 com o pacote [sits](https://e-sensing.github.io/sitsbook/). Cada tarefa corresponde a um conjunto de células de um tile da grade do Brazil Data Cube (BDC) (Ferreira *et al.*, 2020), sobre o qual o analista coleta amostras como quadrados de 10 × 10 pixels ou polígonos, com escala máxima fixada por projeto. O complemento também oferece auditoria das amostras, consulta de séries temporais e validação de mapas segundo Olofsson *et al.* (2014).

## Arquitetura

A coleta dos projetos Vegetação Secundária (Pantanal) e Não Floresta (Amazônia) é feita por meio de uma API publicada em endereço HTTPS. Esse modelo substituiu a gravação direta no PostgreSQL, que exigia acesso à porta do banco, restrito à rede interna do INPE, e a distribuição das credenciais do banco a cada estação. Como as equipes trabalham em locais diversos, inclusive em outras instituições, adotou-se um acesso que funciona em qualquer conexão à internet e não expõe o banco de dados.

O servidor de coleta é uma estação de trabalho sem endereço público fixo nem portas de entrada abertas. Sistemas institucionais como o TerraBrasilis e o TerraAmazon, ao contrário, são hospedados em servidores com domínio do INPE, endereço fixo e portas liberadas pela equipe de infraestrutura. Para suprir essa diferença, o servidor usa o Tailscale Funnel: ele abre uma conexão de saída com a infraestrutura do Tailscale, que lhe encaminha as requisições recebidas em um endereço `https://<computador>.<rede>.ts.net`, com certificado renovado automaticamente e criptografia encerrada no próprio servidor. Os analistas não instalam o Tailscale. Como o complemento depende apenas de um endereço HTTPS e de uma chave de acesso, a migração para um domínio institucional não exige alteração no código.

No servidor, as requisições atravessam quatro camadas:

1. **Controle de acesso**, que exige uma chave individual em cada requisição, guarda apenas o resumo SHA-256 das chaves, distingue os perfis de consulta, escrita e administração (este para administradores e auditores), aceita somente as gravações feitas pelo complemento e registra os acessos;
2. **pygeoapi**, que publica as tabelas segundo o padrão OGC API – Features (OGC, 2022);
3. **PostgreSQL/PostGIS local**, com uma base por projeto contendo amostras, células e seu estado de bloqueio, tiles, classes e camadas de referência do Prodes; banco e pygeoapi aceitam conexões apenas do próprio computador;
4. **Banco central de amostras** do BiomasBR, que recebe, por gatilhos e `postgres_fdw`, cada inserção, alteração ou exclusão feita no banco local. Regras como o preenchimento da ecorregião e a restrição do campo de auditoria às amostras reclassificadas são aplicadas no banco e valem para qualquer versão do complemento.

No complemento, a seleção das células as bloqueia na API em nome do analista. As amostras são gravadas em um pacote de trabalho local (GeoPackage), que tolera quedas de conexão e permite retomar a tarefa, e só são enviadas ao servidor na finalização. As imagens são lidas diretamente do catálogo STAC do BDC.

A solução isola o banco de dados da rede, vincula cada acesso a uma chave pessoal e revogável, usa um padrão aberto e dispensa domínio, endereço fixo e servidor dedicado. Em contrapartida, depende de que o computador servidor permaneça ligado durante a campanha e de um endereço fornecido por terceiro.

## Projetos

| Projeto | Imagens de referência | Camadas de referência |
|---|---|---|
| Vegetação Secundária – Pantanal | julho, agosto e setembro de 2024, 2023 e 2022, menor cobertura de nuvens no mês, R = B08, G = B11, B = B04 | contramáscara: supressão acumulada até 2000, incremento 2004–2023, resíduo até 2023 e marco UE 2020 do Prodes Pantanal |
| Não Floresta – Amazônia | julho de 2026, 2025 e 2024, R = B11, G = B08, B = B04 | contramáscara florestal, hidrografia, supressão, incremento e resíduo do Prodes Não Floresta; TerraClass 2024 |

Os projetos Prodes Amazônia e Prodes Pantanal e a aba de validação ainda usam a conexão direta ao banco e funcionam apenas na rede interna do INPE.

## Instalação

Requisitos: QGIS 3.40 ou posterior (inclusive 4.x) e chave de acesso pessoal, fornecida pela coordenação do projeto.

1. Desinstale a versão anterior, se houver, em **Complementos → Gerenciar e Instalar Complementos → Instalados**.
2. Em **Instalar a partir do ZIP**, selecione o arquivo `.zip` e clique em **Instalar complemento**.

A conexão direta ao banco requer a biblioteca `psycopg2` no Python do QGIS (`python -m pip install --user psycopg2-binary` no OSGeo4W Shell, ou `sudo apt install python3-psycopg2` no Linux) e o arquivo `db_secrets.py`, criado a partir de `db_secrets.example.py`, que não é versionado.

O uso passo a passo está no [manual](MANUAL.md).

## Referências

FERREIRA, K. R. *et al.* Earth observation data cubes for Brazil: requirements, methodology and products. *Remote Sensing*, v. 12, n. 24, 4033, 2020.

OLOFSSON, P.; FOODY, G. M.; HEROLD, M.; STEHMAN, S. V.; WOODCOCK, C. E.; WULDER, M. A. Good practices for estimating area and assessing accuracy of land change. *Remote Sensing of Environment*, v. 148, p. 42–57, 2014.

OPEN GEOSPATIAL CONSORTIUM (OGC). *OGC API – Features – Part 1: Core*. Documento OGC 17-069r4. Wayland: OGC, 2022.

## Licença

Distribuído sob a [GNU General Public License v3.0](LICENSE.txt).
