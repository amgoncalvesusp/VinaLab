# Changelog

## 1.2.0 - 2026-12-07

- Bundle directional and radial CoordiPose D2 docking for rigid receptors on Windows and Linux, including receptor-site diagnostics in the results table and exports.
- Support neutral trigonal arylboronic acid ligands during conversion and pose export.
- Add pH-dependent protein protonation through a separate PDB2PQR/PROPKA companion.

## 1.1.2 - 2026-10-19

- Retry failed Meeko ligand preparation automatically with Open Babel, retaining engine diagnostics and chemistry validation.
- Apply loaded seed/reference and rigid-receptor settings on the next run; snapshot run parameters for reproducible reports.
- Preserve source files during charge repair and reject normalized ligand-name collisions.
- Preserve neighboring PDBQT files during pose export, receptor residue metadata, and docked flexible-receptor coordinates in complexes.
- Show calculation activity, elapsed time and failed-job counts; retain per-run diagnostic logs.
- Reset result annotations between output folders and sort exact zero RMSD correctly.
- Extend source and frozen-runtime regressions for fallback, repeated runs, all export formats and coordinate preservation.

## 1.1.0 - 2026-09-03

Correcoes e melhorias a partir da avaliacao de um usuario (docking de peptideos contra KPC-2).

- Conversor: a protonacao de ligantes pelo Open Babel agora usa pH fisiologico (`-p 7.4`) em vez de `-h`. Arquivos MOL2 de peptideos com terminais carregados (N.4, O.co2) e sem hidrogenios explicitos passam a ser convertidos como na linha de comando.
- Conversor: arquivos MOL2/SDF com varias moleculas deixam de ser truncados em silencio; o log avisa quantas moleculas existem e que apenas a primeira foi convertida.
- Preparar Proteina: nova secao "Ligante co-cristalizado" lista os residuos HETATM do PDB (aguas excluidas, com contagem de atomos) e exporta o residuo escolhido para um PDB proprio. Resolve a extracao de ligantes de estruturas como a 6D15.
- Docking: o seletor de ligante de referencia/base aceita `.pdb` alem de `.pdbqt`, para usar direto o ligante extraido ao centralizar a caixa de busca.
- Resultados: os cabecalhos da tabela deixam de ser cortados (colunas dimensionadas pelo conteudo em vez de esticadas em partes iguais) e os filtros de afinidade/RMSD e o botao de pontuacao passam a exibir o texto completo.
- Resultados: a exportacao de complexos nao trava mais a janela. Falhas agora aparecem em uma mensagem indicando quantos arquivos sairam antes do erro, e o Open Babel tem tempo limite de 120 s por pose.
- Resultados: a exportacao passa a gravar de fato o complexo receptor+pose em um `.pdb` unico (`<pose>_complex.pdb`), com numeracao de atomos continua, a pose como HETATM na cadeia Z e registros CONECT do ligante. A caixa de selecao vem marcada por padrao e o arquivo da pose continua sendo exportado no formato escolhido.
- Testes: o stub de PySide6 do `test_docking_helpers` so e instalado quando o PySide6 realmente falta. Antes ele vazava para os demais modulos de teste no mesmo processo do pytest e quebrava a coleta.
- Empacotamento: os arquivos publicados passam a se chamar `VinaLab-Light-<versao>-...` e o instalador Windows e o atalho Linux exibem "VinaLab Light", deixando a edicao explicita.

## 1.0.1 - 2026-07-07

- Reposiciona a aplicacao como VinaLab Light, uma GUI leve para AutoDock Vina.
- Mantem apenas as funcoes nativas Vina e Vinardo na UI e no fluxo de docking.
- Remove pontuadores externos, GNINA e SMINA dos caminhos de empacotamento Windows/Linux.
- Mantem conversao PDBQT, analise de resultados, relatorios e abertura opcional no PyMOL.
- Adiciona visualizador 3D da caixa de docking com receptor e wireframe atualizado pelos parametros da aba Docking.
- Adiciona ligante de referencia/base para recentralizar e dimensionar a caixa com padding, calcular RMSD das poses contra a referencia e marcar validacao aprovado/reprovado.
- Adiciona grafico score versus RMSD da referencia quando houver dados comparaveis.
- Garante que o fallback AutoDock Vina CLI rode com `native_tool_env`.

## 1.0.0 - 2026-07-06

- Evita janelas de erro do Windows ao detectar DLLs nativas ausentes do `gnina.exe` antes de iniciar o processo.
- Prepara o empacotamento para incluir DLLs libtorch do GNINA Windows somente quando um runtime CUDA completo estiver disponível.
- Reforça a conversão para PDBQT com remoção de saídas antigas, seleção do maior fragmento covalente do ligante e fallback pelo CLI do Open Babel.
- Fortalece os launchers Linux instalado e portátil com caminhos nativos, flags QtWebEngine e diretório de trabalho explícitos.

## 0.0.9 - 2026-07-05

- Corrige de fato o fechamento imediato no Linux: QtWebEngine agora roda em processo unico com GPU/sandbox desativados (`--single-process --no-sandbox --disable-gpu`) e `AA_ShareOpenGLContexts` e definido antes da `QApplication`.
- O pacote congelado nao tenta mais rodar o `launcher.py` ausente quando a verificacao de ambiente falha, evitando um fechamento silencioso.

## 0.0.8 - 2026-07-04

- Corrige o fechamento imediato do aplicativo no Linux: desativa o sandbox do QtWebEngine no pacote congelado (`QTWEBENGINE_DISABLE_SANDBOX`), que impedia a `QWebEngineView` de iniciar a partir do diretorio temporario do PyInstaller.

## 0.0.7 - 2026-07-04

- Corrige a preparacao de receptores PDBQT com localizacao alternativa usando `--default_altloc`.
- Evita falso sucesso quando um `.pdbqt` antigo ja existia na pasta de saida.
- Adiciona o instalador Ubuntu e o pacote Linux portatil ao release 0.0.7.
- Inclui o executavel Linux oficial do GNINA no pacote Ubuntu/Linux para habilitar pontuacao GNINA/CNN.

## 0.0.6 - 2026-06-09

- Design profissional modernizado: tema claro com tokens de cor consistentes, tipografia e espacamento calibrados.
- Barras de rolagem draggaveis (H+V) em todos os paineis laterais com espessura aumentada para melhor usabilidade.
- Protecao contra alteracao acidental de parametros via scroll do mouse: roda do mouse em spinbox/combobox rola o painel sem mudar o valor.
- Handles do splitter redesenhados para nao confundir com barras de rolagem.

## 0.0.5 - 2026-06-09

- Ligantes MOL2 e SDF convertem para PDBQT via Open Babel como fallback.
- Barras de rolagem horizontal e vertical nos paineis de opcoes e workspace lateral.
- Numero maximo de poses aumentado de 20 para 100.
- Checklist de pre-execucao acima do botao Executar.
- "Ajustar caixa ao ligante" centraliza a caixa, remove aviso falso de atomos fora da caixa.
- Graficos de afinidade e clusters interativos com Plotly.
- "Abrir no PyMOL" detecta PyMOL no PATH e em instalacoes Windows (Schrodinger incluido).
- MDAnalysis incluido — interacoes receptor-ligante calculadas novamente.
- Confirmacao ao fechar a janela.
- Estrelas das funcoes de pontuacao removidas do seletor.
- GNINA (CNN) incluido para Windows.
- AutoDock4 exibe mensagem clara sobre necessidade de mapas AutoGrid4.

## 0.0.4 - 2026-06-02

- Prepara release da nova versao com melhorias acumuladas de interface, docking, conversao, resultados e pontuacao.
- Adiciona pacotes Windows portatil e instalador para publicacao no GitHub.
- Atualiza o workflow de release para usar as notas da versao 0.0.4.

## 0.0.2 - 2026-05-16

- Adiciona GitHub Actions para gerar builds nativos de Windows, macOS e Linux a partir de tags `v*`.
- Adiciona empacotamento automatizado dos artefatos e criação de GitHub Release.
- Atualiza README bilíngue com inglês primeiro e português em seguida.
- Mantém dependências opcionais de pontuação fora do bootstrap automático.
- Corrige dependências de build para usar `PySide6`/`PySide6-Addons` em vez de um pacote inexistente `PySide6-WebEngine`.
- Remove a API Python `vina` dos requirements de build, usando o fallback CLI incluído para evitar compilação com Boost nos runners.
- Usa `macos-15-intel` para o build macOS x64 no GitHub Actions.

## 0.0.1 - 2026-05-16

- Primeira versão pública como VinaLab.
- Corrige o pacote Windows para abrir o aplicativo compilado diretamente, sem bootstrap de `.venv` no primeiro uso.
- O instalador Windows agora inclui `Instalar_VinaLab.bat` e remove runtimes legados da pasta instalada.
- Interface desktop para AutoDock Vina com fluxo de conversão, configuração, docking, resultados, visualização 3D e relatórios.
- Conversão de ligantes PDB/MOL2 para PDBQT com validação de geometria via RDKit e fallback Meeko.
- Visualização 3D de receptor e pose de ligante em Py3Dmol/3Dmol.js.
- Tabelas de resultados, interações, clusters e consenso com tooltips em pt-BR.
- Layout responsivo validado para 1280x720, 1920x1080 e 2560x1440.
- Auditoria inicial de strings visíveis em pt-BR.
