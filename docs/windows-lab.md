# CZ Control on the Windows lab PC

Use a permanent checkout and a separate Conda environment for testing. The desktop shortcut runs the source directly from that checkout. Automatic mass-based regulation on physical equipment is disabled in this preview. A software test or Git tag does not establish that a version is ready to control equipment.

## Set up the lab PC once

1. Use a Windows account with access to the private repository. On a shared computer, use individual approved access and keep your GitHub password and tokens out of files.
2. In [GitHub Desktop](https://desktop.github.com/), choose **File → Clone repository**, select **cz-control** and choose a new, writable local folder. Keep the existing lab program in place. Under **Current branch**, select **testing**. Keep the folder in the same location across updates.
3. Open an Anaconda or Miniforge prompt in the folder containing `launch.py` and `environment.yml`. Create the environment once. The initial setup needs access to the specified Conda packages.

```powershell
conda env create -n cz-apple-test -f environment.yml
conda activate cz-apple-test
python -m pytest -q
python launch.py
```

Check for **SIMULATION** in the header. Close the preview after checking it. The launcher loads the adjacent `src` directly. No editable package installation is required.

4. In the same activated prompt, create a distinct test shortcut in the checkout and copy the shortcut to your desktop. This leaves any existing CZ Control shortcut in place.

```powershell
python tools\create_windows_launcher.py --destination "CZ Control - Testing.lnk"
```

## Receive each update

1. Finish the current session and close CZ Control. Keep the current checkout unchanged throughout a run. Note the current commit in GitHub Desktop's **History** tab.
2. In GitHub Desktop confirm **testing** is selected and there are no local edits. Click **Fetch origin**, then **Pull origin** if offered. If an unexpected conflict appears, leave the checkout alone until it is resolved.
3. Check the latest commit and any setup notes. For ordinary source updates, use the same test shortcut. Only update the environment when dependency requirements change. For an updated `environment.yml`, use the following command in the checkout.

```powershell
conda env update -n cz-apple-test -f environment.yml
```

4. Test in simulation. Record the commit hash with your observations. The app can run offline after the dependencies are installed. GitHub access is needed to fetch new commits.

[GitHub Desktop's synchronization guide](https://docs.github.com/en/desktop/working-with-your-remote-repository-on-github-or-github-enterprise/syncing-your-branch-in-github-desktop) describes fetching and pulling.

## Version and data policy

- Develop and push test updates on **testing**. Changes become available to the lab PC after they are committed and pushed. Keep **main** as the comparison baseline. Promote reviewed changes deliberately and tag reproducible milestones.
- Keep a separate approved installation for any real run. Keep its folder, environment and shortcut separate from the testing checkout. To compare older code, open a separate checkout at the recorded commit with the corresponding dependencies.
- The checkout's `local-data/config` and `local-data/recordings` directories are ignored by Git. Back them up independently. Never clean ignored files or delete the checkout as an update method. Save exports outside the source tree. A new clone starts without the instrument settings and run history.
- Record the software commit, dependency versions, trial ID and calibration used for each experiment. Use the lab's storage for those records.
