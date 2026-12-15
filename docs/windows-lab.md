# CZ Control on the Windows lab PC

The lab PC can use the **offline update ZIP** or download the public **testing** branch without a GitHub login. Keep publishing credentials on the Mac. Automatic mass-based regulation on physical equipment is disabled in this preview. The simulation check does not qualify a version for physical operation.

The target lab PC is a 64-bit Windows 11 desktop with an Intel Core i5-14500 and 16 GB of RAM. Use the x86-64 edition of Anaconda. The environment file selects Python 3.12, Tk 8.6 and the Python time-zone database for the calendar. No separate graphics card or GPU packages are required.

## Install without GitHub

1. On the Mac, open `CZ transfers/Windows` next to the development project. Transfer `CZ-Control-update.zip` and `environment.yml` through an approved private lab channel. Use the update ZIP built by the project. GitHub's ordinary source ZIP has no updater. Do not copy a Git password, token or private key. Use a trusted copy and compare the ZIP's SHA-256 with the Mac's `SHA256SUMS.txt` before running it.
2. With both files in the same folder, open **Anaconda Prompt** there. On the first installation, create the environment. This step requires conda-forge access or an approved package mirror.

```bat
conda env create -n cz-apple-test -f environment.yml
```

3. For the first installation and every update, close CZ Control, leave the ZIP intact and run the following in that folder.

```bat
conda activate cz-apple-test
python CZ-Control-update.zip
```

4. The updater verifies the package and runs a temporary 35-second simulation. On success it selects that version. Open **CZ Control - Testing.lnk** inside `%USERPROFILE%\CZ Control Testing`. You can copy that shortcut to your desktop. Confirm the SIMULATION badge. To check the visible dashboard, run `python "%USERPROFILE%\CZ Control Testing\launch.py"` or use the shortcut.
5. On subsequent updates you need only the new ZIP unless the dependency file changed. If it changed, transfer the new environment file too and run `conda env update -n cz-apple-test -f environment.yml` before the update.

The managed launcher locks the installation during use. The installer stores each revision under `versions`, keeps the selection in `active.json` and shares `local-data` across versions. Always use the managed shortcut or top-level launcher. Back up `local-data` separately. Existing standalone or Git installations remain separate. The installer does not import their device settings or recordings.

To reselect the previous installed version in the same environment, close the app and run `python CZ-Control-update.zip --rollback`. This changes the program selection only. Settings, recordings and the Conda environment stay as they are.

## Publishing from the Mac

Each local commit on **testing** builds the update ZIP on the Mac and triggers a normal push of that commit to GitHub. Saving an edit leaves it local. Review staged files before committing because the repository is public. The hook never stages files, changes **main** or uploads the ZIP.

Check `CZ transfers/Windows/Sync status.txt` for the commit and upload result. If the push fails, the ZIP remains available. Once access is restored, run `python tools/publish_testing.py` from the Mac checkout on **testing** to retry. On a new development Mac, configure noninteractive push access for this repository over SSH or HTTPS, then run `python tools/publish_testing.py --install-hook`. Keep private keys outside the checkout.

## Alternative for PCs with Git installed

1. Choose a writable parent folder and leave the existing lab program in place.
2. From that folder run `git clone --branch testing https://github.com/JIAO-Peng-Rui/cz-control.git`. Alternatively, in [GitHub Desktop](https://desktop.github.com/), choose **File → Clone repository**, enter the repository URL and select **testing** under **Current branch**. Keep the checkout in the same location across updates.
3. Open **Anaconda Prompt**. Use `cd /d "C:\path\to\cz-control"` with the actual folder from step 2. Check that `dir` lists both `launch.py` and `environment.yml`. Create the isolated environment once. The initial setup needs access to conda-forge.

```powershell
conda env create -n cz-apple-test -f environment.yml
conda activate cz-apple-test
python tools\check_workstation.py
python -m pytest -q
python launch.py
```

Check for **SIMULATION** in the header. Close the preview after checking it. The launcher loads the adjacent `src` directly. No editable package installation is required.

4. In the same activated prompt, create a distinct test shortcut in the checkout and copy the shortcut to your desktop. This leaves any existing CZ Control shortcut in place.

```powershell
python tools\create_windows_launcher.py --destination "CZ Control - Testing.lnk"
```

## Check the workstation from a source or version folder

On Windows the fixed startup size uses the primary monitor's work area. It leaves space for the taskbar, title, menu and frame. The graphical check reports the space in pixels between the bottom of the displayed content and the bottom of the work area. A negative value indicates overlap. Keep the window on its startup monitor during the check.

Run `python tools\check_workstation.py` in the activated environment before the first session and after an update. Leave the window alone for about 35 seconds. It opens the real dashboard with four simulated instruments, changes workspaces and closes automatically. It ignores saved ports, disables connection setup and removes its temporary recording. It sends no instrument commands.

- Look for **PASS**, about 70 balance readings at 2 Hz, about 35 readings each from the generator, rotation and translation, a completed 30-second mass fit and zero rejected recording events. The console also shows the window size, longest interface delay, CPU time and current process memory.
- The check flags a gap between interface callbacks over one second, fewer than 90% of expected readings, a sampling gap over three intervals, a missing fit or incomplete recording. These checks are for the short simulation only. They do not change operating limits or controller settings.
- If it fails, save the console output and the GitHub Desktop commit ID. Run `python tools\check_workstation.py --headless` to isolate the monitoring and recording check. A headless pass leaves the display untested. If the shortcut fails, launch `python launch.py` from the prompt to see the startup error.
- Inspect the normal simulation at the lab monitor's display scale. Confirm the controls, status and log are readable. The automatic check only measures the outer window and callback timing. Real instrument connections, long-duration operation and physical control require separate validation.

## Update a Git checkout only

1. Finish the current session and close CZ Control. Keep the current checkout unchanged throughout a run. Note the current commit using `git rev-parse --short HEAD` or GitHub Desktop's **History** tab.
2. Run `git status -sb` in the checkout. Confirm **testing** is selected and there are no local edits, then run `git pull --ff-only`. In GitHub Desktop, use **Fetch origin** and then **Pull origin** if offered. If an unexpected conflict appears, leave the checkout alone until it is resolved.
3. Check the latest commit and any setup notes. For ordinary source updates, use the same test shortcut. Only update the environment when dependency requirements change. For an updated `environment.yml`, use the following command in the checkout.

```powershell
conda env update -n cz-apple-test -f environment.yml
```

4. Activate `cz-apple-test`, run the workstation check and test in simulation. Record the commit hash with your observations. The app can run offline after the dependencies are installed. GitHub access is needed to fetch new commits.

[GitHub Desktop's synchronization guide](https://docs.github.com/en/desktop/working-with-your-remote-repository-on-github-or-github-enterprise/syncing-your-branch-in-github-desktop) describes fetching and pulling.

## Version and data policy

- Develop and push test updates on **testing**. Changes become available to the lab PC after they are committed and pushed. Keep **main** as the comparison baseline. Promote reviewed changes deliberately and tag reproducible milestones.
- Keep a separate approved installation for any real run. Keep its folder, environment and shortcut separate from the testing checkout. To compare older code, open a separate checkout at the recorded commit with the corresponding dependencies.
- The checkout's `local-data/config` and `local-data/recordings` directories are ignored by Git. Back them up independently. Never clean ignored files or delete the checkout as an update method. Save exports outside the source tree. A new clone starts without the instrument settings and run history.
- Record the software commit, dependency versions, trial ID and calibration used for each experiment. Use the lab's storage for those records.
