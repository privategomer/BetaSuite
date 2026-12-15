//! Exercise the real filesystem and copy path, replacing only the dialogs,
//! desktop launch and catalog transport with deterministic answers.
use super::*;
use crate::files::copy;
use std::{cell::Cell, fs, sync::Barrier, thread};

struct Fixture {
    dir: PathBuf,
    original: PathBuf,
    result: PathBuf,
    other: PathBuf,
    watch: PathBuf,
}

impl Fixture {
    fn new(case: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("copy-{}-{case}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let original = dir.join("original file.png");
        let result = dir.join("keyed version #2.png");
        let other = dir.join("keyed version #1.png");
        let watch = dir.join("watch");
        fs::create_dir_all(watch.join("nested/sub")).unwrap();
        fs::write(&original, b"original").unwrap();
        fs::write(&result, b"selected").unwrap();
        fs::write(&other, b"other").unwrap();
        Self {
            dir,
            original,
            result,
            other,
            watch,
        }
    }

    fn reply(&self, name: &str, data: Value) -> Result<Value, ErrorCode> {
        match name {
            "catalog.get" => {
                assert_eq!(data, json!({"item": "selected"}));
                Ok(
                    json!({"item":"selected","locations":[{"path":self.original}],
                    "output_files":[{"path":self.other,"present":true},{"path":self.result,"present":true}]}),
                )
            }
            "catalog.folders" => Ok(json!({"folders":[{"path":self.watch,"available":true},
                {"path":self.watch.join("nested"),"available":true}]})),
            _ => panic!("unexpected request {name}"),
        }
    }

    fn selection<'a>(&'a self, request: &'a Request<'a>) -> Selection<'a> {
        Selection {
            item: "selected",
            source: &self.result,
            request,
        }
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.dir).unwrap();
    }
}

fn no_warning(_: &Path, _: Watch) -> Result<bool, ErrorCode> {
    panic!("unexpected confirmation")
}

fn stages(folder: &Path) -> Vec<PathBuf> {
    fs::read_dir(folder)
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|path| path.extension().is_some_and(|ext| ext == "part"))
        .collect()
}

#[test]
fn reveal_requires_the_exact_present_result_and_reports_launch_failure() {
    let f = Fixture::new("show");
    let request = |n: &str, d| f.reply(n, d);
    let mut selection = f.selection(&request);
    let shown = Cell::new(false);
    selection
        .show(|path| {
            assert_eq!(path, f.result);
            shown.set(true);
            Ok(())
        })
        .unwrap();
    assert!(shown.get());
    assert_eq!(
        selection.show(|_| Err("offline".into())).unwrap_err().code,
        "ui.files.reveal_failed"
    );
    selection.source = &f.original;
    assert!(selection.show(|_| panic!()).is_err());
    assert!(selection.save(|| panic!(), no_warning).is_err());
    selection.source = &f.result;
    let stale = |_: &str, _| {
        Ok(
            json!({"item":"selected","locations":[],"output_files":[{"path":f.result,"present":false}]}),
        )
    };
    assert!(f.selection(&stale).show(|_| panic!()).is_err());
    fs::remove_file(&f.result).unwrap();
    assert!(selection.show(|_| panic!()).is_err());
    assert!(selection.save(|| panic!(), no_warning).is_err());
}

#[test]
fn picker_cancel_normal_save_and_authorized_overwrite() {
    let f = Fixture::new("normal");
    let request = |n: &str, d| f.reply(n, d);
    let selected = f.selection(&request);
    assert_eq!(selected.save(|| Ok(None), no_warning).unwrap(), None);
    let outside = f.dir.join("watch sibling");
    fs::create_dir(&outside).unwrap();
    let target = outside.join("a copy.png");
    for _ in 0..2 {
        assert_eq!(
            selected
                .save(|| Ok(Some(target.clone())), no_warning)
                .unwrap()
                .as_deref(),
            target.to_str()
        );
        assert_eq!(fs::read(&target).unwrap(), b"selected");
        fs::write(&target, b"prior").unwrap();
    }
    assert_eq!(fs::read(&f.original).unwrap(), b"original");
    assert_eq!(fs::read(&f.other).unwrap(), b"other");
    assert_eq!(fs::read(&f.result).unwrap(), b"selected");
}

#[test]
fn refuses_original_result_other_version_and_their_links() {
    let f = Fixture::new("protected");
    let request = |n: &str, d| f.reply(n, d);
    let selected = f.selection(&request);
    for path in [&f.original, &f.result, &f.other] {
        let alias = f.dir.join("alias");
        fs::hard_link(path, &alias).unwrap();
        for target in [path, &alias] {
            assert_eq!(
                selected
                    .save(|| Ok(Some(target.clone())), no_warning)
                    .unwrap_err()
                    .code,
                "ui.files.protected"
            );
        }
        fs::remove_file(&alias).unwrap();
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(path, &alias).unwrap();
            assert!(selected
                .save(|| Ok(Some(alias.clone())), no_warning)
                .is_err());
            assert!(alias.is_symlink());
            fs::remove_file(alias).unwrap();
        }
    }
    fs::remove_file(&f.other).unwrap();
    assert!(selected
        .save(|| Ok(Some(f.other.clone())), no_warning)
        .is_err());
    assert!(!f.other.exists());
    assert_eq!(fs::read(&f.original).unwrap(), b"original");
}

#[test]
fn watched_root_and_descendants_require_approval_before_staging() {
    let f = Fixture::new("watched");
    let request = |n: &str, d| f.reply(n, d);
    let selected = f.selection(&request);
    for parent in [&f.watch, &f.watch.join("nested/sub")] {
        let target = parent.join("saved.png");
        let choose = || Ok(Some(target.clone()));
        let asked = Cell::new(0);
        for accepted in [false, true] {
            let result = selected
                .save(choose, |path, watch| {
                    assert_eq!(watch, Watch::Watched);
                    assert_eq!(path, target);
                    assert!(!target.exists() && stages(parent).is_empty());
                    asked.set(asked.get() + 1);
                    Ok(accepted)
                })
                .unwrap();
            assert_eq!(result.is_some(), accepted);
            assert_eq!(target.exists(), accepted);
        }
        assert_eq!(asked.get(), 2);
        assert_eq!(fs::read(target).unwrap(), b"selected");
    }
}

#[test]
fn unrelated_offline_drive_needs_consent_but_never_overrides_protection() {
    let f = Fixture::new("offline");
    let request = |n: &str, d| {
        if n == "catalog.folders" {
            Ok(
                json!({"folders":[{"path":f.dir.join("offline"),"available":false},{"path":f.watch,"available":true}]}),
            )
        } else {
            f.reply(n, d)
        }
    };
    let selected = f.selection(&request);
    assert!(selected
        .save(|| Ok(Some(f.original.clone())), no_warning)
        .is_err());
    for (parent, status) in [(&f.dir, Watch::Uncertain), (&f.watch, Watch::Watched)] {
        let target = parent.join("copy.png");
        for accept in [false, true] {
            selected
                .save(
                    || Ok(Some(target.clone())),
                    |_, watch| {
                        assert_eq!(watch, status);
                        assert!(stages(parent).is_empty());
                        Ok(accept)
                    },
                )
                .unwrap();
            assert_eq!(target.exists(), accept);
        }
    }
}

#[test]
fn invalid_or_failed_watch_queries_never_grant_permission() {
    let f = Fixture::new("invalid");
    let target = f.dir.join("saved.png");
    for reply in [
        Err(unknown()),
        Ok(json!({})),
        Ok(json!({"folders":[{"path":"relative","available":true}]})),
    ] {
        let request = |n: &str, d| {
            if n == "catalog.folders" {
                reply.clone()
            } else {
                f.reply(n, d)
            }
        };
        assert_eq!(
            f.selection(&request)
                .save(|| Ok(Some(target.clone())), no_warning)
                .unwrap_err()
                .code,
            "ui.files.watch_unknown"
        );
        assert!(!target.exists());
    }
}

#[cfg(unix)]
#[test]
fn aliases_in_both_directions_and_changed_parents() {
    use std::os::unix::fs::symlink;
    let f = Fixture::new("links");
    let alias = f.dir.join("alias");
    symlink(f.watch.join("nested"), &alias).unwrap();
    let request = |n: &str, d| f.reply(n, d);
    let target = alias.join("saved.png");
    let selected = f.selection(&request);
    let declined = |_: &Path, w| {
        assert_eq!(w, Watch::Watched);
        Ok(false)
    };
    assert_eq!(
        selected
            .save(|| Ok(Some(target.clone())), declined)
            .unwrap(),
        None
    );
    let linked_root = |n: &str, d| {
        if n == "catalog.folders" {
            Ok(json!({"folders":[{"path":alias,"available":true}]}))
        } else {
            f.reply(n, d)
        }
    };
    assert_eq!(
        f.selection(&linked_root)
            .save(|| Ok(Some(f.watch.join("nested/saved.png"))), declined)
            .unwrap(),
        None
    );
    assert!(selected
        .save(
            || Ok(Some(target.clone())),
            |_, _| {
                fs::remove_file(&alias).unwrap();
                symlink(&f.watch, &alias).unwrap();
                Ok(true)
            }
        )
        .is_err());
    assert!(!target.exists() && !f.watch.join("nested/saved.png").exists());
}

#[test]
fn changing_a_watch_during_copy_aborts_and_cleans_up() {
    let f = Fixture::new("changed-watch");
    let target = f.dir.join("copy.png");
    fs::write(&target, b"prior").unwrap();
    let request = |n: &str, d| {
        if n == "catalog.folders" && !stages(&f.dir).is_empty() {
            Ok(json!({"folders":[{"path":f.dir,"available":true}]}))
        } else {
            f.reply(n, d)
        }
    };
    let selected = f.selection(&request);
    assert!(selected
        .save(|| Ok(Some(target.clone())), no_warning)
        .is_err());
    assert_eq!(fs::read(&target).unwrap(), b"prior");
    assert!(stages(&f.dir).is_empty());
}

#[test]
fn stale_target_and_changed_source_abort_before_copy() {
    let f = Fixture::new("stale");
    let request = |n: &str, d| f.reply(n, d);
    let selected = f.selection(&request);
    let target = f.watch.join("copy.png");
    for path in [&target, &f.result] {
        assert!(selected
            .save(
                || Ok(Some(target.clone())),
                |_, _| {
                    fs::write(path, b"competitor").unwrap();
                    Ok(true)
                }
            )
            .is_err());
        assert_eq!(fs::read(&target).unwrap(), b"competitor");
        assert!(stages(&f.watch).is_empty());
    }
}

#[test]
fn move_without_links_is_atomic_and_never_replaces_a_late_arrival() {
    let f = Fixture::new("move");
    let target = f.dir.join("new");
    copy::publish_new(&f.other, &target).unwrap();
    assert!(!f.other.exists());
    assert!(copy::publish_new(&f.result, &target).is_err());
    assert_eq!(fs::read(&target).unwrap(), b"other");
    assert_eq!(fs::read(&f.result).unwrap(), b"selected");
}

#[test]
fn competing_copies_stage_independently_and_only_one_publishes() {
    let f = Fixture::new("race");
    let target = f.dir.join("new");
    let destination = Destination::inspect(&target).unwrap();
    let barrier = Barrier::new(2);
    let run = |path: &Path| {
        let mut file = File::open(path).unwrap();
        copy::copy_into_place(&mut file, &destination, &target, || {
            barrier.wait();
            let count = stages(&f.dir).len();
            barrier.wait();
            assert_eq!(count, 2);
            Ok(())
        })
    };
    let (a, b) = thread::scope(|scope| {
        let a = scope.spawn(|| run(&f.result));
        let b = run(&f.other);
        (a.join().unwrap(), b)
    });
    assert_ne!(a.is_ok(), b.is_ok());
    assert_eq!(
        fs::read(&target).unwrap(),
        fs::read(if a.is_ok() { &f.result } else { &f.other }).unwrap()
    );
    assert!(stages(&f.dir).is_empty());
}

#[test]
fn windows_case_separator_and_unc_boundaries() {
    assert!(windows_within(
        Path::new(r"\\?\C:\Watch\x"),
        Path::new(r"c:\watch\")
    ));
    assert!(windows_within(
        Path::new(r"\\?\UNC\host\share\x"),
        Path::new(r"\\host\share")
    ));
    assert!(!windows_within(
        Path::new(r"C:\Watch\x"),
        Path::new(r"D:\Watch")
    ));
    assert!(windows_within(
        Path::new(r"C:\Watch\child\x"),
        Path::new("c:/watch")
    ));
    assert!(windows_within(
        Path::new(r"\\server\share\Watch\x"),
        Path::new(r"\\SERVER\share\watch")
    ));
    assert!(!windows_within(
        Path::new(r"C:\Watched\x"),
        Path::new(r"C:\Watch")
    ));
}

#[test]
fn replacement_stage_is_neither_published_nor_deleted_and_retry_succeeds() {
    let f = Fixture::new("retry");
    let target = f.dir.join("existing");
    fs::write(&target, b"prior").unwrap();
    let destination = Destination::inspect(&target).unwrap();
    let mut source = File::open(&f.result).unwrap();
    let attempt = copy::copy_into_place(&mut source, &destination, &target, || {
        let stage = stages(&f.dir).pop().unwrap();
        fs::rename(&stage, f.dir.join("moved")).unwrap();
        fs::write(&stage, b"competitor").unwrap();
        Ok(())
    });
    assert!(attempt.is_err());
    assert_eq!(fs::read(&target).unwrap(), b"prior");
    let stage = stages(&f.dir).pop().unwrap();
    assert_eq!(fs::read(&stage).unwrap(), b"competitor");
    let mut retry = File::open(&f.result).unwrap();
    copy::copy_into_place(&mut retry, &destination, &target, || Ok(())).unwrap();
    assert_eq!(fs::read(&target).unwrap(), b"selected");
    assert_eq!(stages(&f.dir), vec![stage]);
}
