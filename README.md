<h1 align="center">
  <img src="assets/wand.svg" alt="" width="40" align="absmiddle"/>
  Sample Design
</h1>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.8.7-F5A800" />
  <img src="https://img.shields.io/badge/QGIS-3.44%20to%204.2-589632?logo=qgis&logoColor=white" />
  <img src="https://img.shields.io/badge/license-GPLv3-5A7080" />
</p>

Sample Design (SD) is a QGIS plugin developed by the BiomasBR Program at INPE to support the collection of land use and land cover samples for training Sentinel-2 time series classifiers with the [SITS](https://e-sensing.github.io/sitsbook/) package. The plugin coordinates the work of interpreter teams across the whole workflow: it assigns areas to analysts, supports visual interpretation, enables auditing by a second interpreter, and sends the samples to the program's central database. Each area is interpreted only once, and the author and reviewer of every sample are recorded.

## Installation

The plugin supports QGIS 3.44 to 4.2. To install or update:

1. Remove any previous version under **Plugins → Manage and Install Plugins → Installed**.
2. Under **Install from ZIP**, select the `.zip` file.
3. Install the `psycopg2` library in the QGIS Python environment. On Windows, open the **OSGeo4W Shell** (installed with QGIS) and run:

   ```
   python -m pip install --user psycopg2-binary
   ```

   On Linux, run:

   ```
   sudo apt install python3-psycopg2
   ```

4. Request your personal access key from the project coordination.

## Documentation

The [user manual](MANUAL.md) (in Portuguese) describes each step, from login to task completion and auditing. Every step is illustrated with screenshots.

## Methodology

- **Work unit:** cells of the Brazil Data Cube tile grid (Ferreira *et al.*, 2020), locked to the analyst until the task is finished.
- **Imagery:** 16-day Sentinel-2 composites from the BDC S2-16D-2 collection, using the least cloudy composite of each reference month. SD builds them as in-memory VRTs that stream the BDC COGs, so no images are downloaded.
- **Samples:** 10 × 10 pixel squares (100 × 100 m) or polygons, collected at a scale of 1:10,000 or larger.
- **Auditing:** review by a second interpreter, who records the corrected class while keeping the original one.
- **Time series:** median of the pixels within each sample, with optional Savitzky-Golay smoothing.
- **Validation:** map accuracy assessment following Olofsson *et al.* (2014).

## Architecture

The plugin communicates with the server through an HTTPS API. Unlike institutional systems such as TerraBrasilis, which are hosted on servers with a fixed INPE domain and IP address, the collection server is a workstation without a public address, exposed through Tailscale Funnel at a `*.ts.net` address with an automatically managed certificate. Analysts only need QGIS and an access key.

On the server, requests go through an access control layer, which stores keys only as SHA-256 hashes and assigns them read, write or administration profiles, and then reach pygeoapi, which publishes a local PostgreSQL/PostGIS database following the OGC API – Features standard. The database and pygeoapi only accept connections from the server itself, and every write is replicated to the central database through triggers and `postgres_fdw`. On the analyst's side, samples are stored in a local GeoPackage and only uploaded when the task is finished, so work can be interrupted and resumed without a connection.

## Repository structure

- `sample_design.py`: plugin registration in QGIS
- `sampler_dock.py`: main panel and collection tools
- `dialogs.py`: login and class management dialogs
- `api.py`: API client
- `db_manager.py`, `db_config.py`: direct connection and project settings
- `local_store.py`: GeoPackage work package
- `images.py`, `reference_layers.py`: BDC imagery and Prodes and TerraClass layers
- `time_series.py`: time series tab
- `validation_tab.py`, `accuracy.py`: map validation
- `workers.py`: background tasks
- `figures/`: manual figures

## References

FERREIRA, K. R. *et al.* Earth observation data cubes for Brazil: requirements, methodology and products. *Remote Sensing*, v. 12, n. 24, 4033, 2020.

OLOFSSON, P. *et al.* Good practices for estimating area and assessing accuracy of land change. *Remote Sensing of Environment*, v. 148, p. 42–57, 2014.

## License

Distributed under the [GNU General Public License v3.0](https://github.com/migualex/sample-design/blob/main/LICENSE.txt).
