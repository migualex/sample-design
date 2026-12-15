<p align="center">
  <img src="assets/wand.svg" alt="Sample Design" width="120"/>
</p>

<h1 align="center">Sample Design</h1>

<p align="center">
  <img src="https://img.shields.io/badge/versão-0.85-F5A800" />
  <img src="https://img.shields.io/badge/QGIS-3.40%20a%204.x-589632?logo=qgis&logoColor=white" />
  <img src="https://img.shields.io/badge/licença-GPLv3-5A7080" />
</p>

O Sample Design é um complemento (*plugin*) do QGIS desenvolvido no âmbito do Programa BiomasBR, do Instituto Nacional de Pesquisas Espaciais (INPE), para a coleta interativa de amostras destinadas ao treinamento de modelos de inteligência artificial aplicados à classificação de imagens Sentinel-2 com o pacote [sits](https://e-sensing.github.io/sitsbook/).

As funcionalidades incluem integração ao PostgreSQL/PostGIS, autenticação de usuários, gerenciamento de classes personalizadas e acompanhamento em tempo real, com sincronização via *Application Programming Interface* (API). Na rede interna do INPE, as amostras são gravadas diretamente no banco de dados; nos projetos atendidos pela API, o trabalho é armazenado em um pacote local (GeoPackage) e sincronizado com o servidor.

## Funcionalidades

- **Coleta de amostras:** desenho de pontos, quadrados de tamanho pré-definido (10 × 10 pixels) e polígonos, com escala máxima de mapeamento definida por projeto.
- **Distribuição de tarefas:** seleção de tiles e células da grade BDC, com bloqueio por analista e acompanhamento do andamento.
- **Imagens de referência:** carregamento automático de composições Sentinel-2 do Brazil Data Cube (BDC) e de máscaras do Prodes recortadas ao tile da tarefa.
- **Classes do projeto:** edição restrita a administradores e auditores, com atualização automática da lista para todos os usuários.
- **Auditoria:** revisão das amostras coletadas, com registro do rótulo atribuído pelo auditor.
- **Validação:** geração de pontos de validação e estimativa de acurácia e de áreas ajustadas pelo método de Olofsson *et al.* (2014), com leitura opcional das classes de um modelo do sits salvo em formato `.rds`.
- **Séries temporais:** consulta de índices espectrais e da assinatura espectral de cada amostra.

## Requisitos

- QGIS 3.40 ou versão posterior, incluindo a série 4.x.
- Biblioteca `psycopg2`, necessária para a conexão com o banco de dados na rede interna (instruções abaixo).

## Instalação

1. Obtenha o arquivo `.zip` do complemento.
2. No QGIS, acesse **Complementos → Gerenciar e Instalar Complementos → Instalar a partir do ZIP**.
3. Selecione o arquivo e clique em **Instalar complemento**.

### Instalação do psycopg2

O `psycopg2` deve ser instalado no Python do próprio QGIS.

**Windows**

1. No menu Iniciar, abra o **OSGeo4W Shell** da versão do QGIS em uso.
2. Execute:
   ```
   python -m pip install --user psycopg2-binary
   ```
3. Reinicie o QGIS.

**Linux (Ubuntu/Debian)**

1. No terminal, execute:
   ```
   sudo apt install python3-psycopg2
   ```
2. Reinicie o QGIS.

**Verificação:** no QGIS, abra **Complementos → Terminal Python** e digite `import psycopg2`. A ausência de mensagem de erro indica que a instalação foi concluída.

## Configuração

Os parâmetros de conexão com o banco de dados não são versionados neste repositório. Para configurar o acesso, copie o arquivo `db_secrets.example.py` para `db_secrets.py` e informe o endereço do servidor, os usuários e as senhas. Na ausência desse arquivo, o complemento opera exclusivamente por meio da API.

## Uso

1. Acione o ícone **Sample Design** e realize a autenticação, informando bioma e projeto.
2. Selecione o tile e as células da tarefa.
3. Escolha a classe e o modo de desenho e colete as amostras sobre as imagens.
4. Acione **Finalizar** para concluir a tarefa e enviar as amostras.

O procedimento completo encontra-se descrito no [manual](MANUAL.md).

## Referência

OLOFSSON, P.; FOODY, G. M.; HEROLD, M.; STEHMAN, S. V.; WOODCOCK, C. E.; WULDER, M. A. Good practices for estimating area and assessing accuracy of land change. *Remote Sensing of Environment*, v. 148, p. 42–57, 2014.

## Licença

Distribuído sob a [GNU General Public License v3.0](LICENSE.txt).
