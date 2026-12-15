# CZ Control on the Windows lab PC

Use a permanent checkout and a separate Conda environment for testing. The desktop shortcut runs the source directly from that checkout. Automatic mass-based regulation on physical equipment is disabled in this preview. A software test or Git tag does not establish that a version is ready to control equipment.

The target lab PC is a 64-bit Windows 11 desktop with an Intel Core i5-14500 and 16 GB of RAM. Use the x86-64 edition of Anaconda. The environment file selects Python 3.12, Tk 8.6 and the Python time-zone database for the calendar. No separate graphics card or GPU packages are required.

## Set up the lab PC once

1. Use a Windows account with access to the private repository. On a shared computer, use individual approved access and keep your GitHub password and tokens out of files.
2. In [GitHub Desktop](https://desktop.github.com/), choose **File → Clone repository**, select **cz-control** and choose a new, writable local folder. Keep the existing lab program in place. Under **Current branch**, select **testing**. Keep the folder in the same location across updates.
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

## Check the workstation

Run `python tools\check_workstation.py` in the activated environment before the first session and after an update. Leave the window alone for about 35 seconds. It opens the real dashboard with four simulated instruments, changes workspaces and closes automatically. It ignores saved ports, disables connection setup and removes its temporary recording. It sends no instrument commands.

- Look for **PASS**, about 70 balance readings at 2 Hz, about 35 readings each from the generator, rotation and translation, a completed 30-second mass fit and zero rejected recording events. The console also shows the window size, longest interface delay, CPU time and current process memory.
- The check flags a gap between interface callbacks over one second, fewer than 90% of expected readings, a sampling gap over three intervals, a missing fit or incomplete recording. These checks are for the short simulation only. They do not change operating limits or controller settings.
- If it fails, save the console output and the GitHub Desktop commit ID. Run `python tools\check_workstation.py --headless` to isolate the monitoring and recording check. A headless pass leaves the display untested. If the shortcut fails, launch `python launch.py` from the prompt to see the startup error.
- Inspect the normal simulation at the lab monitor's display scale. Confirm the controls, status and log are readable. The automatic check only measures the outer window and callback timing. Real instrument connections, long-duration operation and physical control require separate validation.

## Receive each update

1. Finish the current session and close CZ Control. Keep the current checkout unchanged throughout a run. Note the current commit in GitHub Desktop's **History** tab.
2. In GitHub Desktop confirm **testing** is selected and there are no local edits. Click **Fetch origin**, then **Pull origin** if offered. If an unexpected conflict appears, leave the checkout alone until it is resolved.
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
