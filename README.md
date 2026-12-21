<h1 align="center">
  <img src="assets/wand.svg" alt="" width="40" align="absmiddle"/>
  Sample Design
</h1>

<p align="center">
  <img src="https://img.shields.io/badge/versão-0.8.7-F5A800" />
  <img src="https://img.shields.io/badge/QGIS-3.40%20a%204.x-589632?logo=qgis&logoColor=white" />
  <img src="https://img.shields.io/badge/licença-GPLv3-5A7080" />
</p>

Complemento do QGIS desenvolvido no Programa BiomasBR (INPE) para a coleta de amostras de uso e cobertura da terra usadas no treinamento de classificadores de séries temporais Sentinel-2 com o pacote [sits](https://e-sensing.github.io/sitsbook/). O complemento organiza a distribuição das tarefas entre analistas, a interpretação visual, a auditoria das amostras e o envio dos dados ao banco central do programa, garantindo que cada área seja interpretada uma única vez e que a autoria e a revisão de cada amostra fiquem registradas.

# Instalação

O complemento requer o QGIS 3.40 ou posterior, incluindo a série 4.x. Para instalar ou atualizar:

1. Remova a versão anterior, se houver, em **Complementos → Gerenciar e Instalar Complementos → Instalados**.
2. Em **Instalar a partir do ZIP**, selecione o arquivo `.zip` do complemento.
3. Solicite à coordenação do projeto a sua chave de acesso pessoal.

# Documentação

O [manual](MANUAL.md) descreve o uso passo a passo, do login à finalização da tarefa e à auditoria. Cada etapa é ilustrada com capturas de tela do complemento.

# Metodologia

- **Unidade de trabalho:** células da grade de tiles do Brazil Data Cube (Ferreira *et al.*, 2020), bloqueadas em nome do analista até a finalização.
- **Imagens:** composições Sentinel-2 do catálogo STAC do BDC, com a imagem de menor cobertura de nuvens em cada mês de referência.
- **Amostras:** quadrados de 10 × 10 pixels (100 × 100 m) ou polígonos, coletados em escala igual ou maior que 1:10.000, fora da contramáscara do Prodes.
- **Auditoria:** revisão por um segundo intérprete, que registra a classe corrigida sem apagar a original.
- **Séries temporais:** mediana dos pixels de cada amostra, com suavização Savitzky-Golay opcional.
- **Validação:** avaliação de acurácia de mapas segundo Olofsson *et al.* (2014).

# Arquitetura

O complemento se comunica com o servidor por uma API HTTPS. Diferentemente de sistemas institucionais como o TerraBrasilis, hospedados em servidores com domínio e IP fixos do INPE, o servidor de coleta é uma estação de trabalho sem endereço público, publicada pelo Tailscale Funnel em um endereço `*.ts.net` com certificado automático. Os analistas precisam apenas do QGIS e de uma chave de acesso.

No servidor, as requisições passam por um controle de acesso, que guarda as chaves apenas como resumo SHA-256 e as separa em perfis de consulta, escrita e administração, e chegam ao pygeoapi, que publica um banco PostgreSQL/PostGIS local segundo o padrão OGC API – Features. O banco e o pygeoapi só aceitam conexões do próprio servidor, e cada gravação é replicada no banco central por gatilhos e `postgres_fdw`. No complemento, as amostras ficam em um pacote GeoPackage local e só são enviadas na finalização, o que permite interromper e retomar o trabalho sem conexão.

| Projeto | Acesso | Imagens (R/G/B) |
|---|---|---|
| Vegetação Secundária – Pantanal | API | jul–set de 2024, 2023 e 2022 (B08/B11/B04) |
| Não Floresta – Amazônia | API | jul de 2026, 2025 e 2024 (B11/B08/B04) |
| Prodes Amazônia e Pantanal | banco direto (rede interna do INPE) | — |

# Estrutura do repositório

- `sample_design.py`: registro do complemento no QGIS
- `sampler_dock.py`: painel principal e ferramentas de coleta
- `dialogs.py`: janelas de login, seleção de tarefa e finalização
- `api.py`: cliente da API
- `db_manager.py`, `db_config.py`: conexão direta e configuração dos projetos
- `local_store.py`: pacote de trabalho GeoPackage
- `images.py`, `reference_layers.py`: imagens do BDC e camadas do Prodes e TerraClass
- `time_series.py`: aba de séries temporais
- `validation_tab.py`, `accuracy.py`: validação de mapas
- `workers.py`: tarefas em segundo plano
- `figures/`: figuras do manual

# Tecnologias

QGIS · Python · PostgreSQL/PostGIS · pygeoapi · Tailscale · Brazil Data Cube

# Referências

FERREIRA, K. R. *et al.* Earth observation data cubes for Brazil: requirements, methodology and products. *Remote Sensing*, v. 12, n. 24, 4033, 2020.

OLOFSSON, P. *et al.* Good practices for estimating area and assessing accuracy of land change. *Remote Sensing of Environment*, v. 148, p. 42–57, 2014.

# Licença

Distribuído sob a [GNU General Public License v3.0](LICENSE.txt). O código pode ser usado, modificado e redistribuído, desde que as versões derivadas mantenham a mesma licença.

# Suporte

Dúvidas, sugestões e problemas podem ser registrados na aba **Issues**. Questões sobre chaves de acesso e tarefas devem ser tratadas com a coordenação do projeto.
