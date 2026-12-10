/* 照片選擇器：選照片後顯示縮圖、可以刪掉，並在送出前把每張照片縮小成最長邊 1600px 的 JPEG。
   手機拍的照片常常 3～8 MB，縮小後通常只有幾百 KB，上傳比較快，也不會超過雲端的大小限制。
   用法：<input class="photo-input" type="file" multiple> 後面接一個 <ul class="photo-previews">。 */
(function () {
  var MAX = 3, EDGE = 1600;

  function shrink(file) {
    return new Promise(function (resolve) {
      if (!/^image\//.test(file.type) || file.type === "image/gif") return resolve(file);
      var img = new Image();
      img.onload = function () {
        var scale = Math.min(1, EDGE / Math.max(img.width, img.height));
        if (scale === 1 && file.size < 1024 * 1024) return resolve(file);
        var c = document.createElement("canvas");
        c.width = Math.round(img.width * scale);
        c.height = Math.round(img.height * scale);
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        c.toBlob(function (blob) {
          if (!blob) return resolve(file);
          resolve(new File([blob], file.name.replace(/\.[^.]+$/, "") + ".jpg", { type: "image/jpeg" }));
        }, "image/jpeg", 0.82);
      };
      img.onerror = function () { resolve(file); };  // 瀏覽器讀不了的格式就原檔上傳，交給伺服器檢查
      img.src = URL.createObjectURL(file);
    });
  }

  document.querySelectorAll(".photo-input").forEach(function (input) {
    var list = input.parentNode.querySelector(".photo-previews");
    var files = [];

    function sync() {
      var dt = new DataTransfer();
      files.forEach(function (f) { dt.items.add(f); });
      input.files = dt.files;
    }

    function render() {
      list.innerHTML = "";
      list.hidden = files.length === 0;
      files.forEach(function (f, i) {
        var li = document.createElement("li");
        var img = document.createElement("img");
        img.src = URL.createObjectURL(f);
        img.alt = f.name;
        var rm = document.createElement("button");
        rm.type = "button";
        rm.className = "photo-remove";
        rm.setAttribute("aria-label", input.dataset.removeLabel || "Remove photo");
        rm.textContent = "×";
        rm.onclick = function () { files.splice(i, 1); sync(); render(); };
        li.appendChild(img);
        li.appendChild(rm);
        list.appendChild(li);
      });
    }

    input.addEventListener("change", function () {
      var picked = Array.prototype.slice.call(input.files);
      Promise.all(picked.map(shrink)).then(function (small) {
        files = files.concat(small).slice(0, MAX);
        sync();
        render();
      });
    });
  });
})();
