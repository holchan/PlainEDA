; Observe every effective and recipe pad path independently of pointer addresses.
(defun pedaBoardPadGeometry (pad)
  (pedaRecord "inventory" (list (strcat "board-pad-geometry:" (sprintf nil "%L" pad))
    (foreach mapcar path pad->figure
      (list path
        (list (axlPathGetWidth path)
          (foreach mapcar seg (axlPathGetPathSegs path)
            (list (axlPathSegGetEndPoint seg) (axlPathSegGetArcCenter seg)
              (axlPathSegGetArcClockwise seg) (axlPathSegGetWidth seg)))))))))
