// Finder custom-file icon, using AppKit only; no GUI scripting or app launch.
ObjC.import('AppKit');
ObjC.import('Foundation');

function run(args) {
    if (args.length !== 2) throw new Error('Usage: image.png target.app');
    var image = $.NSImage.alloc.initWithContentsOfFile(args[0]);
    if (!image || image.isNil()) throw new Error('Could not read icon image');
    var workspace = $.NSWorkspace.sharedWorkspace;
    if (!workspace.setIconForFileOptions(image, args[1], 0)) throw new Error('Finder custom icon was not applied');
    return 'Finder custom icon applied';
}
